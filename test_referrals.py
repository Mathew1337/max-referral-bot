import os
import uuid
from concurrent.futures import ThreadPoolExecutor
import pytest
from psycopg import sql
from fastapi.testclient import TestClient
from db import connect,migrate,campaign
from referrals import register,link,check,counts,refresh
from max_api import MaxApiClient,MaxApiError
from service import ingest,process_one,app


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    assert os.environ.get("MAX_MODE")=="mock", "Tests require mock mode"
    name="test_"+uuid.uuid4().hex
    with connect() as db:
        db.execute(sql.SQL("create schema {}").format(sql.Identifier(name)))
    with monkeypatch.context() as ctx:
        ctx.setenv("PGOPTIONS","-c search_path="+name)
        migrate()
        yield
    with connect() as db:
        db.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(name)))


def add(db,uid,ref=None):
    return register(db,{"user_id":uid,"first_name":"Тест"},"ref_"+ref["referral_code"] if ref else "")


def pair(db):
    inviter=add(db,101)
    return inviter,add(db,202,inviter)


def test_new():
    with connect() as db: assert add(db,101)["max_user_id"]==101


def test_repeat_registration():
    with connect() as db: assert add(db,101)["id"]==add(db,101)["id"]


def test_unique_links():
    with connect() as db:
        a,b=pair(db)
        assert link(a)!=link(b) and len(a["referral_code"])==24


def test_stable_link():
    with connect() as db: assert link(add(db,101))==link(add(db,101))


def test_referral():
    with connect() as db:
        a,b=pair(db)
        assert b["referred_by_user_id"]==a["id"] and counts(db,a["id"])["pending"]==1


def test_self():
    with connect() as db:
        a=add(db,101)
        assert add(db,101,a)["referred_by_user_id"] is None


def test_repeat_link():
    with connect() as db:
        a,b=pair(db)
        add(db,202,a)
        assert counts(db,a["id"])["pending"]==1


def test_first_attribution():
    with connect() as db:
        a,b=pair(db)
        assert add(db,202,add(db,303))["referred_by_user_id"]==a["id"]


@pytest.mark.parametrize("mode,status", [("yes","VERIFIED"),("no","CHANNEL_CHECK_PENDING"),("error","VERIFICATION_UNAVAILABLE")])
def test_membership(mode,status,monkeypatch):
    api=MaxApiClient()
    def member(channel,uid):
        if mode=="error": raise MaxApiError(403)
        return mode=="yes"
    monkeypatch.setattr(api,"membership",member)
    with connect() as db:
        a,b=pair(db)
        for _ in range(2): check(db,b,campaign(db),api)
        assert db.execute("select status from referrals").fetchone()["status"]==status
        assert counts(db,a["id"])["yes"]==int(mode=="yes")
        assert db.execute("select count(*) n from outbox").fetchone()["n"]==int(mode=="yes")


def event():
    return {"update_type":"bot_started","timestamp":123,"user":{"user_id":101,"first_name":"А"},"payload":"src_vk"}


def test_duplicate_webhook():
    with connect() as db:
        ingest(db,event())
        ingest(db,event())
        assert process_one(db)
        assert not process_one(db)
        assert db.execute("select acquisition_source from users").fetchone()["acquisition_source"]=="vk"


def test_parallel_invitation():
    with connect() as db: a=add(db,101)
    def process(_):
        with connect() as db:
            b=add(db,202,a)
            check(db,b,campaign(db),MaxApiClient())
    with ThreadPoolExecutor(max_workers=4) as pool: list(pool.map(process,range(4)))
    with connect() as db: assert counts(db,a["id"])["yes"]==1


def test_goal_changes():
    with connect() as db:
        a,b=pair(db)
        check(db,b,campaign(db),MaxApiClient())
        db.execute("update campaigns set required_referrals=2")
        refresh(db,a["id"],campaign(db))
        assert db.execute("select status from users where id=%s",(a["id"],)).fetchone()["status"]=="ACTIVE"


def test_admin_and_webhook():
    client=TestClient(app)
    assert client.get("/",follow_redirects=False).status_code==303
    assert client.post("/webhook",json=event()).status_code==403
    assert client.post("/webhook",json=event(),headers={"X-Max-Bot-Api-Secret":os.environ["WEBHOOK_SECRET"]}).status_code==200
    assert client.post("/login",data={"password":os.environ["ADMIN_PASSWORD"]},follow_redirects=False).status_code==303
    for path in ("/","/users","/settings"): assert client.get(path).status_code==200
    assert client.post("/settings",data={}).status_code==403

