import hashlib
import hmac
import os
import secrets
from datetime import date
from html import escape
from urllib.parse import parse_qs
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from itsdangerous import URLSafeTimedSerializer, BadData
from db import audit,campaign,connect,limited,identity_hash
from referrals import check,link,refresh
from max_api import MaxApiClient

router=APIRouter()
api=MaxApiClient()


def e(v):
    return escape(str(v if v is not None else "—"),quote=True)


def page(title,body,status_code=200):
    css="""*{box-sizing:border-box}body{margin:0;background:#f3f5f3;color:#20342c;font:16px system-ui}main{max-width:1160px;margin:auto;padding:24px}
    nav,a{color:#126647}nav{display:flex;gap:18px;flex-wrap:wrap}section,form{background:white;padding:16px;border-radius:12px;margin:14px 0;overflow:auto}
    label{display:block;margin:10px 0}input,select,textarea,button{font:inherit;padding:8px;max-width:100%}button{cursor:pointer}table{border-collapse:collapse;width:100%}td,th{padding:8px;text-align:left;border-bottom:1px solid #ddd}small{color:#496457}meter{width:120px}"""
    return HTMLResponse(f'<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title><style>{css}</style><main><h1>{e(title)}</h1>{body}</main></html>',
        status_code=status_code,headers={"Cache-Control":"no-store","X-Frame-Options":"DENY","Referrer-Policy":"no-referrer","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"})


def signer():
    return URLSafeTimedSerializer(os.environ["SESSION_SECRET"],salt="referral-admin")


def auth(req:Request):
    try:
        return signer().loads(req.cookies.get("session",""),max_age=28800)
    except BadData:
        raise HTTPException(303,headers={"Location":"/login"})


async def form(req):
    body=await req.body()
    if len(body)>16384:
        raise HTTPException(413)
    return {k:v[0] for k,v in parse_qs(body.decode()).items()}


def csrf(token):
    return f'<input type="hidden" name="csrf" value="{e(token)}">'


def verify(token,f):
    if not secrets.compare_digest(token.encode(),f.get("csrf","").encode()):
        raise HTTPException(403)


def nav():
    return '<nav><a href="/">Сводка и аналитика</a><a href="/users">Участники</a><a href="/settings">Настройки кампании</a></nav>'


@router.get("/login")
def login():
    return login_form()


def login_form(error=False):
    notice="<p>Пароль не подошёл. Попробуйте ещё раз.</p>" if error else ""
    return page("Вход владельца",notice+'<form method="post"><label>Пароль <input type="password" name="password" required autofocus></label><button>Войти</button></form>',403 if error else 200)


@router.post("/login")
async def enter(req:Request):
    f=await form(req)
    # Caddy and the loopback port are the only supported ingress.
    addr=req.client.host if req.client else "unknown"
    with connect() as db:
        blocked=limited(db,"login:"+hashlib.sha256(addr.encode()).hexdigest(),300,12)
    if blocked:
        raise HTTPException(429)
    if not hmac.compare_digest(f.get("password","").encode(),os.environ["ADMIN_PASSWORD"].encode()):
        return login_form(error=True)
    return session_response()


def session_response():
    result=RedirectResponse("/",303,headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})
    result.set_cookie("session",signer().dumps(secrets.token_urlsafe(24)),httponly=True,secure=os.getenv("MAX_MODE")=="live",samesite="strict",max_age=28800)
    return result


def desktop_ticket():
    if os.getenv("MAX_MODE")!="mock" and os.getenv("MAX_TRANSPORT")!="polling":
        raise RuntimeError("Только для локальной демонстрации")
    ticket=secrets.token_urlsafe(32)
    with connect() as db:
        db.execute("""insert into application_settings(key,value) values('desktop_ticket',%s)
            on conflict(key) do update set value=excluded.value,updated_at=now()""",(hashlib.sha256(ticket.encode()).hexdigest(),))
    return ticket


@router.get("/desktop-login")
def desktop_login(ticket:str):
    if os.getenv("MAX_MODE")!="mock" and os.getenv("MAX_TRANSPORT")!="polling": raise HTTPException(404)
    with connect() as db:
        valid=db.execute("""delete from application_settings where key='desktop_ticket' and value=%s
            and updated_at>now()-interval '60 seconds' returning key""",(hashlib.sha256(ticket.encode()).hexdigest(),)).fetchone()
    if not valid:
        return RedirectResponse("/login",303)
    return session_response()


def table(head,rows):
    return "<section><table><tr>"+"".join("<th>"+e(h)+"</th>" for h in head)+"</tr>"+"".join("<tr>"+"".join("<td>"+str(v)+"</td>" for v in row)+"</tr>" for row in rows)+"</table></section>"


@router.get("/")
def home(token=Depends(auth)):
    with connect() as db:
        numbers=db.execute("""select count(*) as total,count(*) filter(where registered_at>=date_trunc('day',now(),'Europe/Moscow')) as today,
            count(*) filter(where registered_at>=now()-interval '7 days') as week,count(*) filter(where registered_at>=now()-interval '30 days') as month,
            count(*) filter(where status='REQUIREMENT_COMPLETED') as complete from users""").fetchone()
        rel=db.execute("select count(*) filter(where status='VERIFIED') as good,count(*) filter(where status not in ('VERIFIED','REJECTED')) as waiting from referrals").fetchone()
        errors=db.execute("""select (select count(*) from membership_checks where status='VERIFICATION_UNAVAILABLE')+
            (select count(*) from outbox where api_code<>200 or status='sending') as n""").fetchone()["n"]
        days=db.execute("""select d::date as day,(select count(*) from users where (registered_at at time zone 'Europe/Moscow')::date=d::date) as starts,
          (select count(*) from referrals where (verified_at at time zone 'Europe/Moscow')::date=d::date) as verified,
          (select count(*) from users where (completed_at at time zone 'Europe/Moscow')::date=d::date) as complete
          from generate_series((now() at time zone 'Europe/Moscow')::date-29,(now() at time zone 'Europe/Moscow')::date,interval '1 day') d order by d desc""").fetchall()
        sources=db.execute("""select coalesce(acquisition_source,'Не указан') s,count(*) n,count(*) filter(where status='REQUIREMENT_COMPLETED') c from users group by 1 order by 2 desc""").fetchall()
        top=db.execute("""select u.id,u.first_name,count(*) n from referrals r join users u on u.id=r.referrer_user_id where r.status='VERIFIED' group by u.id order by n desc limit 10""").fetchall()
        alerts=db.execute("select created_at,action_type,target_user_id,reason from admin_actions order by id desc limit 20").fetchall()
        verified_members=db.execute("select count(distinct user_id) n from membership_checks where status='VERIFIED' and api_response_code=200").fetchone()["n"]
        failed=db.execute("select count(*) n from webhook_events where processing_status='failed'").fetchone()["n"]
    maximum=max(1,*(max(r["starts"],r["verified"],r["complete"]) for r in days))
    def bar(n):
        return f'<meter min="0" max="{maximum}" value="{n}"></meter> {n}'
    ratio=100*verified_members/max(numbers["total"],1)
    return page("Реферальная программа",nav()+table(["Всего","Сегодня","7 дней","30 дней","Выполнили","Подтверждено","Ожидают","Ошибки MAX"],[[*numbers.values(),*rel.values(),errors]])+
        f"<p>Доля регистраций с подпиской, подтверждённой API: {ratio:.1f}%. Ошибки обработки событий: {failed}.</p><h2>Источники</h2>"+table(["Источник","Регистрации","Выполнили"],[map(e,r.values()) for r in sources])+
        "<h2>Активные участники</h2>"+table(["Участник","Подтверждено"],[(f'<a href="/users/{r["id"]}">{e(r["first_name"])}</a>',r["n"]) for r in top])+
        "<h2>Активность за 30 дней</h2>"+table(["Дата МСК","Регистрации","Подтверждения","Выполнено"],[(r["day"],bar(r["starts"]),bar(r["verified"]),bar(r["complete"])) for r in days])+
        "<h2>Журнал действий</h2>"+table(["Дата","Действие","Участник","Причина"],[map(e,r.values()) for r in alerts]))


@router.get("/users")
def users(q:str="",status:str="",since:date|None=None,until:date|None=None,p:int=1,token=Depends(auth)):
    clauses=["true"]
    args=[]
    for cond,val in [("(u.max_user_id::text=%s or u.referral_code=%s)",q),("u.status=%s",status),
                     ("(u.registered_at at time zone 'Europe/Moscow')::date >= %s",since),("(u.registered_at at time zone 'Europe/Moscow')::date <= %s",until)]:
        if val:
            clauses.append(cond)
            args.extend([val]*cond.count("%s"))
    with connect() as db:
        rows=db.execute("""select u.id,u.max_user_id,u.first_name,u.registered_at,u.referral_code,i.max_user_id as inviter,
            count(r.id) as invited,count(r.id) filter(where r.status='VERIFIED') as verified,u.status,u.completed_at
            from users u left join users i on i.id=u.referred_by_user_id left join referrals r on r.referrer_user_id=u.id where """+" and ".join(clauses)+
            " group by u.id,i.max_user_id order by u.id desc limit 100 offset %s",[*args,max(0,p-1)*100]).fetchall()
    from urllib.parse import urlencode
    more="/users?"+urlencode({k:v for k,v in dict(q=q,status=status,since=since,until=until,p=p+1).items() if v})
    return page("Участники",nav()+'<form><input name=q placeholder="MAX ID или код"><select name=status><option value="">Все статусы</option><option>ACTIVE</option><option>REQUIREMENT_COMPLETED</option><option>DISQUALIFIED</option></select><label>С <input type=date name=since> по <input type=date name=until></label><button>Найти</button></form>'+
        table(["MAX ID","Имя","Регистрация","Код","Пригласил","Приглашено","Засчитано","Статус","Дата выполнения"],
            [[f'<a href="/users/{r["id"]}">{e(r["max_user_id"])}</a>',*[e(x) for x in list(r.values())[2:]]] for r in rows])+
        (f'<a href="{e(more)}">Следующие 100</a>' if len(rows)==100 else ""))


@router.get("/users/{uid}")
def detail(uid:int,token=Depends(auth)):
    with connect() as db:
        u=db.execute("select * from users where id=%s",(uid,)).fetchone()
        if not u: raise HTTPException(404)
        rel=db.execute("select referrer_user_id,referred_user_id,status,verified_at,rejection_reason from referrals where referrer_user_id=%s or referred_user_id=%s order by id desc",(uid,uid)).fetchall()
        checks=db.execute("select checked_at,status,api_response_code from membership_checks where user_id=%s order by id desc",(uid,)).fetchall()
        actions=db.execute("select created_at,action_type,reason from admin_actions where target_user_id=%s order by id desc",(uid,)).fetchall()
    return page(f"Участник {u['max_user_id']}",nav()+table(["Поле","Значение"],[(e(k),e(v)) for k,v in u.items()])+f'<label>Персональная ссылка <input readonly size=70 value="{e(link(u))}"></label>'+
        table(["Пригласил","Приглашён","Статус","Подтверждено","Причина"],[map(e,r.values()) for r in rel])+
        table(["Проверка","Результат","HTTP"],[map(e,r.values()) for r in checks])+table(["Дата","Действие","Причина"],[map(e,r.values()) for r in actions])+
        '<form method=post>'+csrf(token)+'<select name=action><option value=check>Проверить в MAX</option><option value=reject>Отменить начисление</option><option value=restore>Восстановить после проверки MAX</option><option value=manual>Подтвердить после ручной проверки</option><option value=exclude>Исключить участника</option><option value=erase>Обезличить и исключить</option></select> <input name=reason placeholder="Основание действия" required> <button>Применить</button></form>')


@router.post("/users/{uid}")
async def change(uid:int,req:Request,token=Depends(auth)):
    f=await form(req)
    verify(token,f)
    reason=f.get("reason","").strip()[:1000]
    action=f.get("action")
    if not reason: raise HTTPException(400)
    with connect() as db:
        db.execute("select pg_advisory_xact_lock(58421)")
        cfg=campaign(db)
        u=db.execute("select * from users where id=%s for update",(uid,)).fetchone()
        if not u: raise HTTPException(404)
        if action in ("reject","exclude","erase"):
            rel=db.execute("update referrals set status='REJECTED',verified_at=null,rejection_reason=%s where referred_user_id=%s returning referrer_user_id",(reason,uid)).fetchone()
            if rel: refresh(db,rel["referrer_user_id"],cfg)
            if action!="reject":
                db.execute("update users set status='DISQUALIFIED',completed_at=null where id=%s",(uid,))
            if action=="erase":
                if u["max_user_id"] is not None:
                    db.execute("insert into erased_users values(%s) on conflict do nothing",(identity_hash(u["max_user_id"]),))
                    db.execute("delete from rate_limits where key=%s",("bot:"+str(u["max_user_id"]),))
                db.execute("update users set max_user_id=null,first_name=null,acquisition_source=null,referral_code=%s where id=%s",(secrets.token_urlsafe(18),uid))
                db.execute("update outbox set body=null,status='erased' where user_id=%s",(uid,))
        elif action in ("manual","check","restore"):
            if action=="manual" and not cfg["manual_review"]: raise HTTPException(403)
            result=check(db,u,cfg,api,restore=action in ("manual","restore"),manual=action=="manual",recheck=True)
            reason+= " — "+result
        else: raise HTTPException(400)
        audit(db,action,uid,reason)
    return RedirectResponse(f"/users/{uid}",303)


@router.get("/settings")
def settings(token=Depends(auth)):
    with connect() as db: cfg=campaign(db)
    names={"name":"Название","description":"Правила программы","required_referrals":"Требуется приглашений","channel_id":"MAX Channel ID","channel_url":"Ссылка канала","welcome":"Приветствие","next_step":"Текст после выполнения","starts_at":"Начало (ISO с часовым поясом)","ends_at":"Окончание (ISO с часовым поясом)"}
    fields="".join(f'<label>{v}<br><input size=72 name="{k}" value="{e(cfg[k] or "")}"></label>' for k,v in names.items())
    for k,v in [("is_active","Кампания активна"),("require_membership","Требовать подписку"),("manual_review","Разрешить ручное подтверждение")]:
        fields+=f'<label><input type=checkbox name="{k}" {"checked" if cfg[k] else ""}> {v}</label>'
    return page("Настройки кампании",nav()+"<form method=post>"+csrf(token)+fields+"<button>Сохранить</button></form>")


@router.post("/settings")
async def save(req:Request,token=Depends(auth)):
    from datetime import datetime
    import re
    f=await form(req)
    verify(token,f)
    try:
        goal=int(f["required_referrals"])
        channel=int(f["channel_id"])
        dates=[datetime.fromisoformat(f[k]) if f.get(k) else None for k in ("starts_at","ends_at")]
        if not all(d is None or d.tzinfo for d in dates) or all(dates) and dates[0]>=dates[1]: raise ValueError()
        if not 1<=goal<=10000 or not -(2**63)<=channel<0 or not re.fullmatch(r"https://max\.ru/[\w-]+",f["channel_url"]): raise ValueError()
    except (ValueError,KeyError):
        raise HTTPException(422,"Проверьте даты, цель и канал")
    with connect() as db:
        db.execute("select pg_advisory_xact_lock(58421)")
        old=campaign(db)
        if old["channel_id"]!=channel and db.execute("select 1 from referrals limit 1").fetchone():
            raise HTTPException(409,"Для смены канала с накопленной историей создайте отдельную кампанию")
        db.execute("""update campaigns set name=%s,description=%s,required_referrals=%s,channel_id=%s,channel_url=%s,
            welcome=%s,next_step=%s,starts_at=%s,ends_at=%s,is_active=%s,require_membership=%s,manual_review=%s where id=1""",
            (f.get("name","")[:128],f.get("description","")[:1500],goal,channel,f["channel_url"],f.get("welcome","")[:1000],f.get("next_step","")[:500],
             *dates,"is_active" in f,"require_membership" in f,"manual_review" in f))
        if old["required_referrals"]!=goal:
            cfg=campaign(db)
            for u in db.execute("select id from users order by id"): refresh(db,u["id"],cfg)
        audit(db,"settings",None,"Изменены настройки кампании")
    return RedirectResponse("/settings",303)

