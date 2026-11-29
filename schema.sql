create table if not exists schema_versions(version int primary key);
create table if not exists campaigns(
 id int primary key check(id=1), name text not null default 'Новости города',
 description text not null default 'Приглашайте новых участников по своей ссылке.',
 required_referrals int not null default 1 check(required_referrals between 1 and 10000),
 channel_id bigint not null default -10000000000001, channel_url text not null default 'https://max.ru/example_channel',
 is_active boolean not null default true, starts_at timestamptz, ends_at timestamptz,
 require_membership boolean not null default true, manual_review boolean not null default true,
 welcome text not null default 'Добро пожаловать! Получите персональную ссылку для приглашения друзей в наш новостной канал Кубани.',
 next_step text not null default '', check(starts_at is null or ends_at is null or starts_at < ends_at));
insert into campaigns(id) values(1) on conflict do nothing;
create table if not exists users(id bigserial primary key,max_user_id bigint unique,first_name text,
 referral_code text unique not null,referred_by_user_id bigint references users,
 acquisition_source text,registered_at timestamptz not null default now(),status text not null default 'ACTIVE',completed_at timestamptz);
create table if not exists referrals(id bigserial primary key,referrer_user_id bigint not null references users,
 referred_user_id bigint not null references users,campaign_id int not null references campaigns,
 status text not null, created_at timestamptz not null default now(),verified_at timestamptz,rejection_reason text,
 unique(campaign_id,referred_user_id),check(referrer_user_id<>referred_user_id));
create index if not exists referral_lookup on referrals(referrer_user_id,status);
create table if not exists membership_checks(id bigserial primary key,user_id bigint references users,campaign_id int references campaigns,checked_at timestamptz default now(),status text,api_response_code int);
create table if not exists webhook_events(id bigserial primary key,event_fingerprint text unique not null,event_type text,received_at timestamptz default now(),processed_at timestamptz,processing_status text default 'pending',payload jsonb);
create index if not exists pending_events on webhook_events(id) where processing_status='pending';
create table if not exists admin_actions(id bigserial primary key,action_type text,target_user_id bigint references users,reason text,created_at timestamptz default now());
create table if not exists application_settings(key text primary key,value text,updated_at timestamptz default now());
create table if not exists outbox(id bigserial primary key, user_id bigint references users,body jsonb,callback_id text, status text default 'pending',attempts int default 0,due timestamptz default now(),api_code int);
create index if not exists due_messages on outbox(due) where status='pending';
create table if not exists rate_limits(key text primary key, bucket bigint, hits int);
insert into schema_versions values(1) on conflict do nothing;
create table if not exists erased_users(identity_hash text primary key);
insert into schema_versions values(2) on conflict do nothing;
alter table webhook_events add column if not exists attempts int not null default 0;
insert into schema_versions values(3) on conflict do nothing;

