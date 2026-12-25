"""Admin view for the shared store, reusing the local workbench origin boundary."""
import argparse
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse,JSONResponse
from starlette.routing import Route
import uvicorn

from mcp_server import respond
from repository import Cache,GitHub
from shared_memory import Service


def make_app(service,port):
    host=f"127.0.0.1:{port}"
    def reviewed(**params):
        return service.review(**params,verify_context=True)

    actions={"list":service.list_candidates,"review":reviewed,"read":service.read_memory,"reconcile":service.reconcile_candidate,"feedback":service.feedback_report}

    async def page(request:Request):
        if request.headers.get("host")!=host:
            return HTMLResponse("Local workbench only",status_code=403)
        return HTMLResponse(Path(__file__).with_name("workbench.html").read_text(encoding="utf8"),
            headers={"Cache-Control":"no-store","X-Frame-Options":"DENY",
                "Content-Security-Policy":"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"})

    async def api(request:Request):
        if (request.headers.get("host")!=host or request.headers.get("origin")!=f"http://{host}"
                or request.headers.get("x-memory-action")!="shared-memory-workbench"):
            return JSONResponse({"error":"local origin required"},status_code=403)
        try:
            data=await request.json()
            result=await run_in_threadpool(respond,actions[data["action"]],**data.get("args",{}))
            return JSONResponse({"result":result},headers={"Cache-Control":"no-store"})
        except (ValueError,TypeError,KeyError) as error:
            return JSONResponse({"error":str(error)},status_code=400)

    return Starlette(routes=[Route("/",page),Route("/api",api,methods=["POST"])])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True,type=Path)
    parser.add_argument("--port",type=int,default=18769)
    parser.add_argument("--test-ref")
    parser.add_argument("--protocol-sha", required=True)
    args=parser.parse_args()
    remote=GitHub(args.test_ref)
    remote.verify_entrypoint(args.protocol_sha)
    uvicorn.run(make_app(Service(remote,Cache(args.db,remote.ref)),args.port),host="127.0.0.1",port=args.port)


if __name__=="__main__":
    main()
