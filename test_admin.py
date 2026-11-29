import os
from html.parser import HTMLParser
from fastapi.testclient import TestClient
from db import connect
from referrals import counts
from service import app,ingest,process_one
from test_referrals import isolated,pair,event


class Csrf(HTMLParser):
    def handle_starttag(self,tag,attrs):
        field=dict(attrs)
        if field.get("name")=="csrf": self.token=field["value"]


def admin():
    client=TestClient(app)
    client.post("/login",data={"password":os.environ["ADMIN_PASSWORD"]})
    parser=Csrf()
    parser.feed(client.get("/settings").text)
    return client,parser.token


def test_review_cycle():
    client,token=admin()
    with connect() as db: a,b=pair(db)
    for action,n in [("check",1),("reject",0),("check",0),("restore",1),("restore",1),("erase",0)]:
        resp=client.post(f"/users/{b['id']}",data={"action":action,"reason":"Проверка администратором","csrf":token})
        assert resp.status_code==200
        with connect() as db: assert counts(db,a["id"])["yes"]==n
    with connect() as db:
        ev=event()
        ev["user"]["user_id"]=202
        ingest(db,ev)
        process_one(db)
        assert db.execute("select count(*) n from users where max_user_id=202").fetchone()["n"]==0
        assert db.execute("select count(*) n from admin_actions").fetchone()["n"]==6


def test_paused_campaign():
    with connect() as db:
        db.execute("update campaigns set is_active=false")
        ingest(db,event())
        assert process_one(db)
        assert not db.execute("select id from users").fetchone()


def test_settings_goal():
    client,token=admin()
    with connect() as db: a,b=pair(db)
    client.post(f"/users/{b['id']}",data={"action":"check","reason":"Тест","csrf":token})
    result=client.post("/settings",data={"csrf":token,"name":"Кубань","required_referrals":"2","channel_id":"-10000000000001","channel_url":"https://max.ru/example_channel","require_membership":"on","is_active":"on"})
    assert result.status_code==200
    with connect() as db:
        assert db.execute("select status from users where id=%s",(a["id"],)).fetchone()["status"]=="ACTIVE"

