import argparse
import os
from pathlib import Path
import secrets


def init():
    example=Path(__file__).with_name(".env.example")
    # Exclusive creation preserves credentials on repeated runs.
    with example.with_name(".env").open("x",encoding="utf-8") as f:
        for line in example.read_text().splitlines():
            key=line.partition("=")[0]
            if key in {"POSTGRES_PASSWORD","ADMIN_PASSWORD","WEBHOOK_SECRET","SESSION_SECRET"}:
                line=key+"="+secrets.token_urlsafe(32)
            f.write(line+"\n")
    example.with_name(".env").chmod(0o600)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["init","subscribe","probe","simulate"])
    parser.add_argument("--user",type=int)
    parser.add_argument("--payload",default="")
    args=parser.parse_args()
    if args.action=="init":
        init()
        return
    from max_api import MaxApiClient
    from db import campaign,connect
    api=MaxApiClient()
    if args.action=="simulate":
        if not api.mock or not args.user:
            parser.error("simulate requires mock mode and --user")
        import time
        from service import ingest
        with connect() as db:
            ingest(db,{"update_type":"bot_started","timestamp":time.time_ns()//1000000,"user":{"user_id":args.user,"first_name":"Тест"},"payload":args.payload})
        return
    if api.mock: parser.error("configure live mode first")
    me=api.request("GET","/me")
    if me.get("username")!=os.environ["BOT_USERNAME"]:
        parser.error("BOT_USERNAME does not match the token")
    with connect() as db: cfg=campaign(db)
    membership=api.request("GET",f"/chats/{cfg['channel_id']}/members/me")
    if not (membership.get("is_admin") or membership.get("is_owner")):
        parser.error("bot needs administrator access")
    if args.action=="probe":
        if not args.user: parser.error("--user is required")
        print("Membership:",api.membership(cfg["channel_id"],args.user))
    else:
        url="https://"+os.environ["DOMAIN"]+"/webhook"
        subscriptions=api.request("GET","/subscriptions")["subscriptions"]
        if any(s["url"]!=url for s in subscriptions):
            parser.error("Token already has another webhook")
        api.request("POST","/subscriptions",json={"url":url,"secret":os.environ["WEBHOOK_SECRET"],"update_types":["bot_started","message_callback","message_created"]})
        print("Webhook registered")


if __name__=="__main__":
    main()

