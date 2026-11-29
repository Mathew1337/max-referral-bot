import os
import re
import secrets
from urllib.parse import quote
from psycopg.types.json import Jsonb
from db import audit, campaign, limited, identity_hash
from max_api import MaxApiError


def link(user):
    return f"https://max.ru/{os.environ['BOT_USERNAME']}?start=ref_{user['referral_code']}"


def register(db, actor, payload):
    uid = actor["user_id"]
    db.execute("select pg_advisory_xact_lock(%s::bigint)", (uid,))
    user = db.execute("select * from users where max_user_id=%s",(uid,)).fetchone()
    inviter = None
    if re.fullmatch(r"ref_[A-Za-z0-9_-]{24}", payload):
        inviter = db.execute("select * from users where referral_code=%s and status<>'DISQUALIFIED'",(payload[4:],)).fetchone()
    if user:
        if inviter and inviter["id"] != user["referred_by_user_id"]:
            audit(db,"attribution_blocked",user["id"],"Самоприглашение или попытка изменить источник")
        return user
    source = payload[4:] if payload in {"src_vk","src_tg","src_max","src_ads"} else None
    while True:
        user = db.execute("""insert into users(max_user_id,first_name,referral_code,referred_by_user_id,acquisition_source)
            values(%s,%s,%s,%s,%s) on conflict(referral_code) do nothing returning *""",
            (uid,actor.get("first_name","")[:128],secrets.token_urlsafe(18),inviter and inviter["id"],source)).fetchone()
        if user:
            break
    if inviter:
        db.execute("""insert into referrals(referrer_user_id,referred_user_id,campaign_id,status)
            values(%s,%s,1,'REFERRAL_LINKED')""",(inviter["id"],user["id"]))
    return user


def counts(db, uid):
    return db.execute("""select count(*) filter(where status='VERIFIED') as yes,
        count(*) filter(where status not in ('VERIFIED','REJECTED')) as pending from referrals where referrer_user_id=%s""",(uid,)).fetchone()


def refresh(db, uid, cfg):
    n = counts(db,uid)["yes"]
    done = n >= cfg["required_referrals"]
    db.execute("""update users set status=%s,completed_at=case when %s then coalesce(completed_at,now()) end
        where id=%s and status<>'DISQUALIFIED'""",("REQUIREMENT_COMPLETED" if done else "ACTIVE",done,uid))
    return n


def queue(db, uid, text, buttons=None, callback=None):
    body = {"text":text}
    if buttons:
        body["attachments"]=[{"type":"inline_keyboard","payload":{"buttons":buttons}}]
    db.execute("insert into outbox(user_id,body,callback_id) values(%s,%s,%s)",(uid,Jsonb(body),callback))


def check(db,user,cfg,api,*,restore=False,manual=False,recheck=False):
    rel = db.execute("select * from referrals where referred_user_id=%s for update",(user["id"],)).fetchone()
    if not cfg["running"] or not rel or user["status"]=="DISQUALIFIED":
        return "Сейчас приглашение нельзя подтвердить."
    if rel["status"]=="VERIFIED" and not recheck:
        return "Ваше приглашение уже засчитано."
    if rel["status"]=="REJECTED" and not restore:
        return "Приглашение отклонено администратором."
    inviter = db.execute("select * from users where id=%s for update",(rel["referrer_user_id"],)).fetchone()
    if inviter["status"]=="DISQUALIFIED":
        return "Участие пригласившего приостановлено."
    code = None
    if manual or not cfg["require_membership"]:
        status = "VERIFIED"
    else:
        try:
            status = "VERIFIED" if api.membership(cfg["channel_id"],user["max_user_id"]) else "CHANNEL_CHECK_PENDING"
            code = 200
        except MaxApiError as exc:
            status,code = "VERIFICATION_UNAVAILABLE",exc.code
    db.execute("insert into membership_checks(user_id,campaign_id,status,api_response_code) values(%s,1,%s,%s)",
               (user["id"],"MANUAL_VERIFIED" if manual else status,code))
    if rel["status"]=="VERIFIED":
        return {"VERIFIED":"Членство подтверждено.","CHANNEL_CHECK_PENDING":"Сейчас подписка отсутствует. При необходимости отмените начисление.","VERIFICATION_UNAVAILABLE":"Проверка недоступна."}[status]
    if rel["status"]=="REJECTED" and status!="VERIFIED":
        return "Восстановление требует подтверждения."
    db.execute("""update referrals set status=%s,verified_at=case when %s then now() end,rejection_reason=null
        where id=%s""",(status,status=="VERIFIED",rel["id"]))
    if status=="VERIFIED":
        n = refresh(db,inviter["id"],cfg)
        goal = cfg["required_referrals"]
        result = f"По вашей ссылке зарегистрировался новый участник. Подтверждено {n} из {goal}."
        if n >= goal:
            result += " Условие выполнено! " + cfg["next_step"]
        queue(db,inviter["id"],result)
        return "Приглашение засчитано."
    if status=="CHANNEL_CHECK_PENDING":
        return "Подпишитесь на канал, затем нажмите «Проверить подписку»."
    return "MAX пока не подтвердил подписку. Попробуйте позже."


def handle(db,event,api):
    actor,cmd,payload,callback = (event[k] for k in ("actor","cmd","payload","callback"))
    uid = actor["user_id"]
    cfg = campaign(db)
    if db.execute("select 1 from erased_users where identity_hash=%s",(identity_hash(uid),)).fetchone():
        return
    if limited(db,f"bot:{uid}",60,12):
        u=db.execute("select id from users where max_user_id=%s",(uid,)).fetchone()
        if not limited(db,f"alert:{uid}",60,1):
            audit(db,"rate_limit",u and u["id"],"Превышен лимит действий участника")
        return
    if not cfg["running"]:
        # Do not register people or establish attribution outside campaign dates.
        u=db.execute("select id from users where max_user_id=%s",(uid,)).fetchone()
        if u:
            queue(db,u["id"],"Приём участников сейчас закрыт.",callback=callback)
        return
    user=register(db,actor,payload)
    if user["status"]=="DISQUALIFIED":
        queue(db,user["id"],"Участие приостановлено администратором.",callback=callback)
        return
    personal=link(user)
    def button(label,action):
        return {"text":label,"type":"callback","payload":action}
    keyboard=[
        [{"text":"Поделиться","type":"link","url":"https://max.ru/:share?text="+quote("Новости Кубани. Присоединяйтесь! "+personal,safe="")},
         {"text":"Скопировать","type":"clipboard","payload":personal}],
        [button("Моя ссылка","link"),button("Мой прогресс","progress")],
        [{"text":"Открыть канал","type":"link","url":cfg["channel_url"]},button("Проверить подписку","check")],
        [button("Правила","rules"),button("Помощь","help")]]
    goal=cfg["required_referrals"]
    text=""
    if cmd=="check" or (user["referred_by_user_id"] and not cfg["require_membership"] and cmd=="start"):
        text=check(db,user,cfg,api)
    elif cmd=="rules":
        text=cfg["description"]+f" Нужно приглашений: {goal}. Учитывается первый запуск новым пользователем. Храним MAX ID, имя, источник, приглашения и результаты проверки."
    elif cmd=="help":
        text="Отправьте другу персональную ссылку. Друг должен впервые запустить бота по ней."+(" Затем подписаться и нажать «Проверить подписку»." if cfg["require_membership"] else "")
    elif cmd=="progress":
        c=counts(db,user["id"])
        text=f"Подтверждено {c['yes']} из {goal}. Ожидают проверки: {c['pending']}. "+("Условие выполнено." if c["yes"]>=goal else "Условие пока не выполнено.")
    else:
        text=cfg["welcome"]+f"\n\nВаша персональная ссылка\n{personal}\n\nПриглашено друзей: {counts(db,user['id'])['yes']} из {goal}."
        if user["referred_by_user_id"] and cfg["require_membership"]:
            text+="\nПодпишитесь на канал и нажмите «Проверить подписку»."
    queue(db,user["id"],text,keyboard,callback)

