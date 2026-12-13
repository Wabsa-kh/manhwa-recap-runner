alter table public.production_queue
  add column if not exists storage_remote text
    check (storage_remote ~ '^[A-Za-z0-9_-]+:$'),
  add column if not exists closing_message text
    check (char_length(closing_message) <= 600);

grant insert (closing_message) on public.production_queue to authenticated;

create or replace function public.claim_production_on_drive(owner uuid, worker text, default_remote text)
returns setof public.production_queue
language sql set search_path = pg_catalog, public as $$
  with candidate as (
    select id from public.production_queue
    where owner_id = owner and not operator_hold
      and (status in ('queued','paused') or (status = 'running' and coalesce(lease_until, created_at) <= now()))
    order by created_at, id limit 1 for update skip locked
  )
  update public.production_queue as q
  set status='running', worker_run_id=worker, lease_until=now()+interval '6 hours',
      storage_remote=coalesce(q.storage_remote, default_remote)
  from candidate where q.id=candidate.id returning q.*;
$$;
revoke all on function public.claim_production_on_drive(uuid,text,text) from public, anon, authenticated;
grant execute on function public.claim_production_on_drive(uuid,text,text) to service_role;
