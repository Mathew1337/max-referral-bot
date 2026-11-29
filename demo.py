"""Run inside the local mock container. Events enter through the HTTP webhook."""
import os
import time
import uuid

import httpx

from db import connect


def wait_row(query, args):
    for _ in range(60):
        with connect() as db:
            row = db.execute(query, args).fetchone()
        if row:
            return row
        time.sleep(0.3)
    raise RuntimeError("Демонстрационное событие не обработано за 18 секунд")


def main():
    if os.environ["MAX_MODE"] != "mock":
        raise SystemExit("Демонстрация доступна только в локальном режиме mock")
    headers = {"X-Max-Bot-Api-Secret": os.environ["WEBHOOK_SECRET"]}
    def send(kind, **fields):
        event = dict(update_type=kind, timestamp=time.time_ns() // 1000000, **fields)
        httpx.post("http://127.0.0.1:8100/webhook", headers=headers, json=event).raise_for_status()

    anna = {"user_id": 101, "first_name": "Анна (пример)"}
    ivan = {"user_id": 202, "first_name": "Иван (пример)"}
    lookup = "select * from users where max_user_id=%s"
    send("bot_started", user=anna, payload="src_vk")
    owner = wait_row(lookup, (101,))
    send("bot_started", user=ivan, payload="ref_" + owner["referral_code"])
    guest = wait_row(lookup, (202,))
    for _ in range(2):
        send("message_callback", callback={"user": ivan, "callback_id": uuid.uuid4().hex, "payload": "check"})
    wait_row("select id from referrals where referrer_user_id=%s and referred_user_id=%s and status='VERIFIED'",
             (owner["id"], guest["id"]))
    print("Карточки:", owner["id"], guest["id"])
    with connect() as db:
        print(db.execute("select status, (select count(*) from referrals where referrer_user_id=users.id and status='VERIFIED') as confirmed from users where id=%s",(owner["id"],)).fetchone())


if __name__ == "__main__":
    main()
