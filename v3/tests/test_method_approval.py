from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from method_approval import method_digest
from repository import Cache
from review_pr import make_proposal
from shared_memory import Service, candidate, pending_path
from fixtures import agent, contextual, finding
from test_records import Remote, assessment


class MethodApproval(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.remote = Remote()
        self.service = Service(self.remote, Cache(Path(temp.name) / "approval.sqlite", self.remote.ref))
        self.item = contextual(origin_type="observed")

    def approve(self):
        proof = {"locator": "conversation://synthetic/confirmation/5",
                 "quote": "I approve this exact method for future reuse in the stated scope.",
                 "date": "2000-01-01T00:00:00Z"}
        self.item["method_approval"] = {**proof, "digest": method_digest(self.item)}
        return proof

    def review(self, ident, confirmation=None, patch=None):
        return self.service.review("CREATE", assessment(), self.remote.head(),
                                   candidate_id=ident, owner_confirmation=confirmation, patch=patch,
                                   review_context=finding(), reviewer=agent())

    def test_unapproved_tested_method_and_alternate_types_are_blocked(self):
        for kind in ("method", "project", "experience", "knowledge", "meta"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "bound"):
                self.service.submit({**self.item, "type": kind})
        self.assertEqual(self.service.submit(self.item, offrecord=True), {"status": "offrecord"})

    def test_approved_method_survives_review_and_recall(self):
        proof = self.approve()
        ident = self.service.submit(self.item)["id"]
        with self.assertRaisesRegex(ValueError, "independently verify"):
            self.review(ident, {**proof, "quote": "Looks good."})
        with self.assertRaisesRegex(ValueError, "this text and scope"):
            self.review(ident, proof, {"applicability": "Broadened scope"})
        self.review(ident, proof)
        items = self.service.recall(self.item["summary"])["items"]
        self.assertEqual(len(items), 1)
        pointer = items[0]
        card = self.remote.data[self.remote.head()][pointer["path"]]
        del card["method_approval"]
        isolated = Service(self.remote, Cache(Path(self.service.cache.path).parent / "isolated.sqlite",
                                              self.remote.ref))
        self.assertEqual(isolated.recall(self.item["summary"])["items"], [])
        self.assertIsNone(isolated.read_memory(pointer["id"], pointer["path"])["memory"])

    def test_legacy_direct_pending_can_be_deferred_but_not_admitted(self):
        record = candidate(self.item)
        ident = record["id"]
        self.service.cache.stage(pending_path(ident), record)
        self.assertEqual(self.service.sync()["results"][0]["status"], "needs_review")
        self.remote.data[self.remote.head()][pending_path(ident)] = record
        with self.assertRaisesRegex(ValueError, "bound"):
            make_proposal(self.service, [{"candidate_id": ident, "action": "CREATE",
                                         "question": "Approve?"}], agent(), self.remote.head())
        with self.assertRaisesRegex(ValueError, "bound"):
            self.review(ident, self.approve())
        self.service.review("DEFER", assessment(decision="needs_review"), self.remote.head(),
                            candidate_id=ident)
