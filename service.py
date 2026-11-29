import hashlib
import hmac
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from psycopg.types.json import Jsonb
from db import connect, migrate
from max_api import MaxApiClient, MaxApiError
from referrals import handle

log=logging.getLogger("uvicorn.error")
api=MaxApiClient()
stop=threading.Event()


def normalize(raw):
    kind=raw.get("update_type")
    callback=None
    payload=""
    if kind=="bot_started":
        actor=raw["user"]
        cmd="start"
        payload=raw.get("payload") or ""
        key=[kind,actor["user_id"],raw["timestamp"],payload]
    elif kind=="message_callback":
        cb=raw["callback"]
        actor,callback,cmd=cb["user"],cb["callback_id"],cb.get("payload","")
        key=[kind,callback]
    elif kind=="message_created":
        msg=raw["message"]
        if msg["recipient"].get("chat_type")!="dialog":
            return
        actor=msg["sender"]
        cmd=(msg["body"].get("text") or "").lower().strip().lstrip("/")
        key=[kind,msg["body"]["mid"]]
    else:
        return
    uid=actor["user_id"]
    if actor.get("is_bot") or type(uid) is not int or not 0<uid<2**63:
        return
    if not isinstance(payload,str) or len(payload)>128 or not isinstance(cmd,str):
        raise ValueError()
    aliases={"мой прогресс":"progress","правила":"rules","помощь":"help","моя ссылка":"link","пригласить друга":"link","начать":"start"}
    cmd=aliases.get(cmd,cmd)
    normalized={"actor":{"user_id":uid,"first_name":str(actor.get("first_name") or "")[:128]},
                "cmd":cmd if cmd in {"progress","rules","help","check","start"} else "link",
                "payload":payload,"callback":callback}
    return hashlib.sha256(json.dumps(key).encode()).hexdigest(),kind,normalized


def ingest(db,raw):
    value=normalize(raw)
    if value:
        fingerprint,kind,body=value
        db.execute("""insert into webhook_events(event_fingerprint,event_type,payload) values(%s,%s,%s)
            on conflict(event_fingerprint) do nothing""",(fingerprint,kind,Jsonb(body)))


def process_one(db):
    if not db.execute("select pg_try_advisory_xact_lock(58421) as ok").fetchone()["ok"]:
        return False
    event=db.execute("select * from webhook_events where processing_status='pending' order by id limit 1 for update").fetchone()
    if not event:
        return False
    try:
        with db.transaction():
            handle(db,event["payload"],api)
    except Exception as exc:
        log.error("Referral event %d failed: %s",event["id"],type(exc).__name__)
        db.execute("""update webhook_events set attempts=attempts+1,
            processing_status=case when attempts>=2 then 'failed' else 'pending' end where id=%s""",(event["id"],))
        return True
    db.execute("update webhook_events set processing_status='done',processed_at=now(),payload=null where id=%s",(event["id"],))
    return True


def deliver():
    with connect() as db:
        row=db.execute("""select o.*,u.max_user_id from outbox o join users u on u.id=o.user_id
            where o.status='pending' and o.due<=now() order by o.id limit 1 for update of o skip locked""").fetchone()
        if not row:
            return False
        db.execute("update outbox set status='sending',attempts=attempts+1 where id=%s",(row["id"],))
    # A crash after this commit leaves delivery uncertain. Never resend blindly.
    status,code="sent",200
    try:
        api.send(row["max_user_id"],row["body"],row["callback_id"])
    except MaxApiError as exc:
        code=exc.code
        status="pending" if code==429 and row["attempts"]<5 else "uncertain" if code==0 or code>=500 else "failed"
    with connect() as db:
        db.execute("""update outbox set status=%s,api_code=%s,due=now()+interval '60 seconds',
            body=case when %s='sent' then null else body end where id=%s""",(status,code,status,row["id"]))
    return True


def worker():
    while not stop.is_set():
        try:
            with connect() as db:
                worked=process_one(db)
            sent=deliver()
            if not worked and not sent:
                stop.wait(0.8)
        except Exception as exc:
            log.error("Referral worker error %s",type(exc).__name__)
            stop.wait(2)


def poll_updates():
    while not stop.is_set():
        try:
            with connect() as db:
                if not db.execute("select pg_try_advisory_xact_lock(58422) ok").fetchone()["ok"]:
                    stop.wait(1)
                    continue
                row=db.execute("select value from application_settings where key='poll_marker'").fetchone()
                params={"timeout":4,"limit":100,"types":"bot_started,message_callback,message_created"}
                if row:
                    params["marker"]=row["value"]
                batch=api.request("GET","/updates",params=params)
                for update in batch["updates"]:
                    ingest(db,update)
                if batch.get("marker") is not None:
                    db.execute("""insert into application_settings(key,value) values('poll_marker',%s)
                        on conflict(key) do update set value=excluded.value,updated_at=now()""",(str(batch["marker"]),))
                db.execute("""insert into application_settings(key,value) values('poll_health','ok')
                    on conflict(key) do update set updated_at=clock_timestamp()""")
            stop.wait(0.3)
        except Exception as exc:
            log.error("MAX polling failed: %s",str(exc) if isinstance(exc,MaxApiError) else type(exc).__name__)
            stop.wait(3)


@asynccontextmanager
async def lifespan(app):
    for key in ("WEBHOOK_SECRET","ADMIN_PASSWORD","SESSION_SECRET"):
        if len(os.environ.get(key,""))<16:
            raise RuntimeError(f"Configure {key}")
    if os.getenv("MAX_MODE","mock") not in ("mock","live") or not os.getenv("BOT_USERNAME"):
        raise RuntimeError("Check MAX_MODE and BOT_USERNAME")
    if not api.mock and not os.getenv("MAX_TOKEN"):
        raise RuntimeError("Configure MAX_TOKEN")
    migrate()
    with connect() as db:
        identity=("mock:" if api.mock else "live:")+os.environ["BOT_USERNAME"]
        db.execute("insert into application_settings(key,value) values('bot_identity',%s) on conflict do nothing",(identity,))
        if db.execute("select value from application_settings where key='bot_identity'").fetchone()["value"]!=identity:
            raise RuntimeError("Use a separate database for a different bot or mode")
    stop.clear()
    thread=threading.Thread(target=worker,daemon=True)
    thread.start()
    app.state.worker=thread
    polling=None
    if os.getenv("MAX_TRANSPORT")=="polling" and not api.mock:
        if api.request("GET","/me").get("username")!=os.environ["BOT_USERNAME"]:
            raise RuntimeError("Unexpected bot identity")
        if api.request("GET","/subscriptions")["subscriptions"]:
            raise RuntimeError("Webhook already active")
        polling=threading.Thread(target=poll_updates,daemon=True)
        polling.start()
    yield
    stop.set()
    if polling:
        polling.join(12)
    thread.join(20)


app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)


@app.get("/health")
def health():
    with connect() as db:
        db.execute("select 1")
        if os.getenv("MAX_TRANSPORT")=="polling" and not api.mock:
            if not db.execute("select 1 from application_settings where key='poll_health' and updated_at>now()-interval '35 seconds'").fetchone():
                raise HTTPException(503,"Ожидаем ответ MAX")
    if not app.state.worker.is_alive():
        raise HTTPException(503)
    return {"status":"ok","mode":"mock" if api.mock else "live"}


@app.post("/webhook")
async def webhook(req:Request):
    if not hmac.compare_digest(req.headers.get("X-Max-Bot-Api-Secret","").encode(),os.environ["WEBHOOK_SECRET"].encode()):
        raise HTTPException(403)
    data=bytearray()
    async for chunk in req.stream():
        data.extend(chunk)
        if len(data)>262144:
            raise HTTPException(413)
    try:
        raw=json.loads(data)
        with connect() as db:
            ingest(db,raw)
    except (ValueError,TypeError,KeyError,AttributeError):
        raise HTTPException(400,"Некорректное событие") from None
    return {"ok":True}


from admin import router
app.include_router(router)

