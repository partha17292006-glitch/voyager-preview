"""End-to-end private preview tests. Set TEST_PG_URL to a disposable local PostgreSQL URL."""
import json
import os
import re
import secrets
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch, Mock
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage, AIMessage

from core.capacity import Customer, charge
from main import create_app
from memory.storage import transaction
from providers.provider import serp_search, refresh_fares
from evaluation.fixtures import Provider, Clock
from test_specialists import Script


class Echo:
    def bind_tools(self, *args):
        return self

    def invoke(self, messages):
        text = " / ".join(m.content for m in messages if isinstance(m, HumanMessage))
        return AIMessage(content=text, usage_metadata=dict(input_tokens=50,output_tokens=10,total_tokens=60))


class CachedEcho(Echo):
    """Like a later call in a v5 turn: most of the prompt is served from the provider's cache."""
    def invoke(self, messages):
        reply = super().invoke(messages)
        reply.usage_metadata = dict(input_tokens=50, output_tokens=10, total_tokens=60,
                                    input_token_details={"cache_read": 45})
        return reply


class Accounts(unittest.TestCase):
    def setUp(self):
        self.owner = secrets.token_urlsafe(32)
        self.pw = secrets.token_urlsafe(18)
        self.enterContext(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED":"1", "VOYAGER_OWNER_CODE":self.owner,
            "RENDER":"", "RENDER_EXTERNAL_URL":"", "VOYAGER_PROVIDER":"groq", "VOYAGER_ENGINE":"specialists",
            "LANGSMITH_TRACING":"false","LANGCHAIN_TRACING_V2":"false","ORS_API_KEY":"","SERP_API_KEY":"offline-test-key"}))
        self.enterContext(patch("requests.sessions.Session.request",side_effect=AssertionError("unexpected network")))
        self.path = str(Path(self.enterContext(tempfile.TemporaryDirectory()))/"accounts.db")
        self.trip = str(uuid4())

    @contextmanager
    def running(self, model=None):
        with TestClient(create_app(model=model or Echo(),database=self.path,accounts=True),
                        base_url="https://testserver") as c:
            c.headers.update({"x-voyager":"1"})
            yield c

    def access(self,c,name,code="",action="signup",pw=None,status=200):
        r=c.post("/account/access/"+action,json={"username":name,"password":pw or self.pw,"code":code})
        self.assertEqual(status,r.status_code,r.text[:100] if not r.is_success else "unexpected success")
        if status==200:
            self.assertIn("HttpOnly",r.headers["set-cookie"])
            if self.path.startswith("postgres"): self.assertIn("Secure",r.headers["set-cookie"])
            c.headers["X-Voyager-Account"]=re.search('data-account="([^"]+)"',c.get("/").text)[1]
            return r.json()["recovery_code"]

    def payload(self,text):
        return dict(prompt=text,thread_id=self.trip,turn_id=str(uuid4()))

    def test_signin_recovery_expiry_and_csrf(self):
        with self.running() as c:
            self.assertIn("Welcome back", c.get("/").text)
            r=c.post("/chat",json=self.payload("test"),headers={"Authorization":"Bearer "+secrets.token_urlsafe(32)})
            self.assertEqual(r.status_code,401)
            self.assertEqual(c.post("/chat/stream",json=self.payload("x")).status_code,401)
            self.assertEqual(c.post("/itinerary.pdf",json={}).status_code,401)
            self.assertEqual(c.post("/account/access/signup",headers={"X-Voyager":""},json={}).status_code,403)
            invalid=c.post("/account/access/signup",json=dict(username="x",password=self.pw))
            self.assertNotIn(self.pw,invalid.text)
            self.access(c,"alice","wrong",status=401)
            recovery=self.access(c,"alice",self.owner)
            self.access(c,"bob",self.owner,status=401)
            cookie=c.cookies.get("voyager_local")
            self.assertEqual(c.post("/account/logout").status_code,200)
            self.assertEqual(c.get("/account/workspace").status_code,401)
            self.access(c,"alice",action="login")
            newpw=secrets.token_urlsafe(16)
            fresh=self.access(c,"alice",recovery,"recover",newpw)
            self.assertNotEqual(recovery,fresh)
            self.access(c,"alice",recovery,"recover",status=401)
            self.access(c,"alice",action="login",status=401)
            self.access(c,"alice",action="login",pw=newpw)
            with transaction(c.app.state.db) as q:
                row=q.execute("SELECT password_hash,recovery_hash FROM voyager_users").fetchone()
                self.assertTrue(row[0].startswith("$argon2id$"))
                self.assertNotEqual(row[1],fresh)
                self.assertFalse(q.execute("SELECT 1 FROM voyager_sessions WHERE digest=?",(cookie,)).fetchone())
                q.execute("UPDATE voyager_sessions SET expires=1")
            self.assertEqual(c.get("/account/workspace").status_code,401)

    def test_access_control_disable_and_revoke(self):
        with self.running() as c:
            self.access(c,"jules",self.owner)
            code=c.post("/account/invites").json()["code"]
            self.access(c,"rory",code)
            self.access(c,"other",code,status=401)
            self.assertEqual(c.post("/account/invites").status_code,403)
            self.assertEqual(c.get("/account/members").status_code,403)
            member=c.headers["x-voyager-account"]
            self.access(c,"jules",action="login")
            self.assertEqual(c.get("/account/workspace",headers={"X-Voyager-Account":member}).status_code,403)
            self.assertEqual(c.post(f"/account/members/{member}/disable").status_code,200)
            self.access(c,"rory",action="login",status=401)
            self.assertEqual(c.post(f"/account/members/{member}/enable").status_code,200)
            self.access(c,"rory",action="login")

    def test_restart_isolation_replay_delete(self):
        with self.running() as c:
            self.access(c,"alice",self.owner)
            invite=c.post("/account/invites").json()["code"]
            msg=self.payload("alice-only")
            result=c.post("/chat/stream",json=msg)
            self.assertEqual(json.loads(result.text.splitlines()[-1])["type"],"result",result.text[-200:])
            self.assertIn("alice-only",c.post("/chat",json=msg).json()["reply"])
            self.assertEqual(c.post("/chat",json={**msg,"prompt":"different"}).status_code,409)
            lib=dict(revision=0,versions=[],preferences={"pace":"calm"},destinations=["kyoto","agra"])
            for invalid in [["../private"],["a"*49],["kyoto"]*101]:
                self.assertEqual(c.put("/account/library",json={**lib,"destinations":invalid}).status_code,422)
            self.assertEqual(c.put("/account/library",json=lib).status_code,200)
            self.assertEqual(c.put("/account/library",json=lib).status_code,409)
            self.assertEqual(c.get("/account/members").json()["usage"]["model"],1)
        with self.running() as c:
            self.access(c,"bob",invite)
            self.assertEqual(c.get("/account/trips/"+self.trip).status_code,404)
            self.assertEqual(c.get("/account/workspace").json()["library"],{})
            other=c.post("/chat",json={**msg,"prompt":"bob-only"}).json()["reply"]
            self.assertNotIn("alice-only",other)
            self.access(c,"alice",action="login")
            stored=c.get("/account/workspace").json()["library"]
            self.assertEqual(stored["preferences"]["pace"],"calm")
            self.assertEqual(stored["destinations"],lib["destinations"])
            self.assertIn("alice-only",c.get("/account/trips/"+self.trip).text)
            follow=c.post("/chat",json=self.payload("continue")).json()["reply"]
            self.assertIn("alice-only",follow)
            self.assertNotIn("bob-only",follow)
            self.assertEqual(c.delete("/account/trips/"+self.trip).status_code,200)
            self.assertEqual(c.get("/account/trips/"+self.trip).status_code,404)
            self.assertNotIn("alice-only",c.post("/chat",json=self.payload("fresh")).json()["reply"])
            self.access(c,"bob",action="login")
            self.assertIn("bob-only",c.get("/account/trips/"+self.trip).text)

    def test_cached_prompt_tokens_are_not_counted(self):
        from core.capacity import uncached_tokens
        self.assertEqual(uncached_tokens({"total_tokens": 60, "input_token_details": {"cache_read": 45}}), 15)
        self.assertEqual(uncached_tokens({"total_tokens": 60, "input_token_details": {"cache_read": None}}), 60)
        self.assertEqual(uncached_tokens(None), 0)
        # Each turn costs 15 uncached tokens, so four turns fit a 60-token minute that full counting would break.
        with self.running(model=CachedEcho()) as c, patch.dict(os.environ, {"VOYAGER_MODEL_TPM": "60"}):
            self.access(c, "alice", self.owner)
            for prompt in ("first", "second", "third", "fourth"):
                self.assertEqual(c.post("/chat", json=self.payload(prompt)).status_code, 200, prompt)

    def test_budget_cache_and_queue(self):
        with self.running() as c, patch.dict(os.environ,{"VOYAGER_QUEUE_SECONDS":"1","VOYAGER_MODEL_TPM":"60"}):
            self.access(c,"alice",self.owner)
            self.assertEqual(c.post("/chat",json=self.payload("first")).status_code,200)
            self.assertEqual(c.post("/chat",json=self.payload("second")).status_code,429)
            db=c.app.state.db
            a,b=Customer(db,"a",""),Customer(db,"b","")
            with a.slot():
                with self.assertRaises(HTTPException), a.slot(): pass
                with self.assertRaises(HTTPException), b.slot(): pass
            with b.slot(): pass
            def attempt(i):
                try:
                    charge(db,"test",str(i),[(None,60,3)])
                    return 1
                except HTTPException: return 0
            with ThreadPoolExecutor(8) as pool: self.assertEqual(sum(pool.map(attempt,range(12))),3)
            params=dict(engine="google_hotels",q="Delhi")
            with patch("providers.provider.request_json",return_value={"properties":[{"name":"one"}],"private":"omit"}) as req:
                with a.slot(): serp_search(params)
                with b.slot():
                    self.assertNotIn("private",serp_search(params))
                    self.assertEqual(req.call_count,1)
                    serp_search({**params,"q":"Kolkata"})
                    flag=refresh_fares.set(True)
                    try: serp_search(params)
                    finally: refresh_fares.reset(flag)
                    self.assertEqual(req.call_count,3)

    def test_specialist_metering(self):
        model=Script()
        provider=Provider()
        model.show=True
        with self.running(model) as c, patch("main.datetime",Clock):
            def search(method,url,**kwargs):
                response = Mock(ok=True, status_code=200, headers={})
                response.json.return_value=provider.search(kwargs["params"])
                return response
            self.enterContext(patch("providers.provider.requests.request",side_effect=search))
            self.access(c,"tester",self.owner)
            response=c.post("/chat",json=self.payload("Plan a trip"))
            self.assertEqual(response.json()["completion"]["status"],"complete",response.text[:160])
            self.assertEqual(c.get("/account/members").json()["usage"]["model"],9)
            self.assertEqual(c.get("/account/members").json()["usage"]["SerpApi"],3)
            self.assertEqual(len(provider.calls),3)

    def test_parallel_users_queued_and_isolated(self):
        with self.running() as c:
            self.access(c,"alice",self.owner)
            def credentials():
                return {"Cookie":"; ".join(k+"="+v for k,v in c.cookies.items()),
                        "X-Voyager-Account":c.headers["X-Voyager-Account"]}
            alice=credentials()
            self.access(c,"bob",c.post("/account/invites").json()["code"])
            bob=credentials()
            common=self.payload("same ids")
            def send(headers,text):
                response=c.post("/chat/stream",json={**common,"prompt":text},headers=headers)
                frames=[json.loads(line) for line in response.iter_lines()]
                self.assertEqual(frames[-1]["type"],"result",frames[-1])
                return frames[-1]["response"]["reply"]
            with ThreadPoolExecutor(2) as pool:
                first=pool.submit(send,alice,"first-only")
                second=pool.submit(send,bob,"second-only")
                self.assertIn("first-only",first.result())
                self.assertIn("second-only",second.result())
                self.assertNotIn("second-only",first.result())
                self.assertNotIn("first-only",second.result())
            self.assertNotIn("first-only",c.get("/account/trips/"+self.trip).text)
            self.assertNotIn("second-only",c.get("/account/trips/"+self.trip,headers=alice).text)

    def test_auth_failures_limited_and_invites_expire(self):
        with self.running() as c:
            self.access(c,"alice",self.owner)
            invitation=c.post("/account/invites").json()["code"]
            with transaction(c.app.state.db) as q:
                q.execute("UPDATE voyager_invites SET expires=0")
            self.access(c,"bob",invitation,status=401)
            for _ in range(10):
                self.access(c,"unknown",action="login",status=401)
            self.access(c,"unknown",action="login",status=429)

    def test_local_sign_in_can_be_turned_off(self):
        with patch.dict(os.environ, {"VOYAGER_ACCOUNTS": "off"}), \
                TestClient(create_app(model=Echo(), database=self.path)) as c:
            self.assertNotIn("accounts", c.get("/health").json())
            self.assertIn('id="prompt"', c.get("/").text)
            self.assertEqual(c.post("/account/access/login", json={}).status_code, 404)
        with patch.dict(os.environ, {"VOYAGER_ACCOUNTS": "off", "RENDER": "true"}), \
                TestClient(create_app(model=Echo(), database=":memory:")) as c:
            self.assertEqual(c.get("/health").json()["accounts"], "setup_required")
            self.assertIn("Private preview", c.get("/").text)

    def test_locked_render_without_database(self):
        with patch.dict(os.environ,{"RENDER":"true"}),self.running() as c:
            self.assertEqual(c.get("/health").json()["accounts"],"setup_required")
            self.assertEqual(c.post("/chat",json=self.payload("hello")).status_code,503)
            self.assertIn("Private preview",c.get("/").text)


@unittest.skipUnless(os.getenv("TEST_PG_URL"),"requires isolated PostgreSQL")
class PostgreSQL(Accounts):
    def setUp(self):
        super().setUp()
        import psycopg
        from urllib.parse import urlsplit
        url=os.environ["TEST_PG_URL"]
        assert urlsplit(url).hostname in ("localhost","127.0.0.1")
        schema="test_"+uuid4().hex
        conn=self.enterContext(psycopg.connect(url,autocommit=True))
        conn.execute("CREATE SCHEMA "+schema)
        self.addCleanup(conn.execute,"DROP SCHEMA "+schema+" CASCADE")
        self.path=url+("?options=-csearch_path%3D"+schema)

    def test_locked_render_without_database(self):
        self.path=":memory:"
        super().test_locked_render_without_database()
