alter table manhwa.production_queue
  add column if not exists title text check (char_length(title) <= 150),
  add column if not exists first_chapter integer not null default 1 check (first_chapter between 1 and last_chapter),
  add column if not exists target_minutes integer not null default 10 check (target_minutes between 1 and 120),
  add column if not exists operator_hold boolean not null default false,
  add column if not exists worker_run_id text,
  add column if not exists lease_until timestamptz;

alter table manhwa.production_runs
  add column if not exists queue_id uuid references manhwa.production_queue(id),
  add column if not exists progress jsonb not null default '{}'::jsonb,
  add column if not exists outputs jsonb not null default '[]'::jsonb;

grant insert (title,first_chapter,target_minutes) on manhwa.production_queue to authenticated;
create index if not exists production_queue_ready
  on manhwa.production_queue (owner_id, created_at)
  where status <> 'completed';

create or replace function manhwa.claim_production(owner uuid, worker text)
returns setof manhwa.production_queue
language sql set search_path = pg_catalog, manhwa as $$
  with candidate as (
    select id from manhwa.production_queue
    where owner_id = owner and not operator_hold
      and (status in ('queued','paused') or (status = 'running' and coalesce(lease_until, created_at) <= now()))
    order by created_at, id limit 1 for update skip locked
  )
  update manhwa.production_queue as q
  set status='running', worker_run_id=worker, lease_until=now()+interval '6 hours'
  from candidate where q.id=candidate.id returning q.*;
$$;
revoke all on function manhwa.claim_production(uuid,text) from public, anon, authenticated;
grant execute on function manhwa.claim_production(uuid,text) to service_role;

create or replace function manhwa.set_production_hold(job uuid, held boolean)
returns boolean
language sql security definer set search_path = pg_catalog, manhwa as $$
  with changed as (
    update manhwa.production_queue
    set operator_hold=held
    where id=job and owner_id=(select auth.uid()) and status <> 'completed'
    returning id
  ) select exists (select 1 from changed);
$$;
revoke all on function manhwa.set_production_hold(uuid,boolean) from public, anon;
grant execute on function manhwa.set_production_hold(uuid,boolean) to authenticated;
