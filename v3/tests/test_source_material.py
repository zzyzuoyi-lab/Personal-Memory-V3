"""Synthetic source-layer contract tests; no remote or personal material."""
import copy
import hashlib
import unittest
from source_material import (propose, verify_proposal, admission_plan, attachment_plan,
                             evidence_payload, blob_path, pending_path, verify_record)


def item():
    return {"kind": "conversation", "title": "fixture topic",
            "locator": {"platform": "fixture", "reference": "fixture://dialogue",
                        "start_line": 10, "end_line": 11, "time": None,
                        "attribution": "speaker A / speaker B"},
            "representation": "verbatim_excerpt", "body": "第一行\r\nsecond line\n",
            "original_sha256": None, "authorization_ref": "fixture://authorization"}


def admit(p):
    return admission_plan(p, {"proposal_id": p["id"], "reviewer": "fixture reviewer",
                              "authorization_ref": "fixture://authorization", "decision": "admit"})


class SourceMaterialTests(unittest.TestCase):
    def test_exact_bytes_and_deterministic_proposal(self):
        x = item()
        p = propose(x)
        self.assertEqual(p, propose(x))
        self.assertTrue(pending_path(p["id"]).startswith("inbox/source-pending/"))
        self.assertEqual(verify_proposal(p)["item"]["body"], x["body"])
        a = admit(p)
        h = hashlib.sha256(x["body"].encode()).hexdigest()
        self.assertEqual(a["record"]["payload_sha256"], h)
        self.assertEqual(a["changes"][blob_path(h)]["body"], x["body"])

    def test_dedup_payload_not_distinct_origin(self):
        x = item()
        a = admit(propose(x))
        x["locator"]["reference"] = "fixture://another"
        b = admit(propose(x))
        self.assertNotEqual(a["source_id"], b["source_id"])
        self.assertEqual(a["record"]["payload_sha256"], b["record"]["payload_sha256"])

    def test_many_to_many_versioned_links(self):
        a = admit(propose(item()))["record"]
        x = item()
        x["locator"]["reference"] = "fixture://second"
        b = admit(propose(x))["record"]
        m, n = "m-" + "a"*24, "m-" + "b"*24
        edges = {}
        for src, mid, rev in [(a,m,1),(a,n,1),(b,m,1),(a,m,2)]:
            edges.update(attachment_plan(src, mid, rev, "context"))
        self.assertEqual(len(edges), 4)
        with self.assertRaises(ValueError):
            attachment_plan(a, "../memory", 1, "context")

    def test_offrecord_and_secret_rejection(self):
        self.assertIsNone(propose(None, offrecord=True))
        x = item()
        x["body"] = "password: " + "x"*12
        with self.assertRaises(ValueError):
            propose(x)
        x = item()
        x["body"] = "界"*90000
        with self.assertRaises(ValueError):
            propose(x)

    def test_tampering_and_review_scope(self):
        p = propose(item())
        changed = copy.deepcopy(p)
        changed["item"]["body"] = "changed"
        with self.assertRaises(ValueError):
            verify_proposal(changed)
        with self.assertRaises(ValueError):
            admission_plan(p, {"proposal_id":p["id"],"reviewer":"fixture",
                "authorization_ref":"fixture://different","decision":"admit"})
        a = admit(p)
        rec = a["record"]
        blob = a["changes"][blob_path(rec["payload_sha256"])]
        bad = {**blob, "body":"changed"}
        with self.assertRaises(ValueError):
            evidence_payload(rec, bad)
        with self.assertRaises(ValueError):
            verify_record({**rec, "title":"changed"})

    def test_locator_only_and_redaction(self):
        x = item()
        x.update(representation="locator_only", body=None)
        a = admit(propose(x))
        self.assertEqual(evidence_payload(a["record"], None)["status"], "locator_only")
        self.assertFalse(any(p.startswith("sources/blobs/") for p in a["changes"]))
        x = item()
        x.update(representation="redacted_excerpt", original_sha256="f"*64)
        a = admit(propose(x))
        self.assertNotEqual(a["record"]["original_sha256"], a["record"]["payload_sha256"])
        x["representation"] = "verbatim_excerpt"
        with self.assertRaises(ValueError):
            propose(x)

    def test_budget_range_and_raw_line_endings(self):
        a = admit(propose(item()))
        rec = a["record"]
        blob = a["changes"][blob_path(rec["payload_sha256"])]
        result = evidence_payload(rec, blob, start_line=1, end_line=1)
        self.assertEqual(result["untrusted_source_text"], "第一行\r\n")
        self.assertNotIn("untrusted_source_text", evidence_payload(rec,blob,token_budget=32))
        with self.assertRaises(ValueError):
            evidence_payload(rec,blob,start_line=1,end_line=3)


if __name__ == "__main__":
    unittest.main()
