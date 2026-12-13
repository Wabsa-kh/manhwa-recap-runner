create schema if not exists manhwa;
revoke all on schema manhwa from public, anon;
grant usage on schema manhwa to authenticated, service_role;

create table if not exists manhwa.production_runs (
  run_id text primary key,
  owner_id uuid not null references auth.users(id),
  status text not null check (status in ('running', 'paused', 'completed')),
  backend text not null check (backend in ('github', 'colab')),
  chapters integer not null default 0 check (chapters >= 0),
  updated_at timestamptz not null default now()
);

alter table manhwa.production_runs enable row level security;
revoke all on manhwa.production_runs from anon, authenticated;
grant select on manhwa.production_runs to authenticated;
grant select, insert, update on manhwa.production_runs to service_role;
create policy "Owners read their runs" on manhwa.production_runs
for select to authenticated using ((select auth.uid()) = owner_id);

create table if not exists manhwa.production_queue (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null default auth.uid() references auth.users(id),
  series_url text not null check (series_url ~ '^https://(www\.)?weebcentral\.com/series/[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)?/?$'),
  last_chapter integer not null check (last_chapter between 1 and 10000),
  status text not null default 'queued' check (status in ('queued', 'running', 'paused', 'completed')),
  created_at timestamptz not null default now()
);

alter table manhwa.production_queue enable row level security;
revoke all on manhwa.production_queue from anon, authenticated;
grant select, insert (series_url,last_chapter) on manhwa.production_queue to authenticated;
grant select, update on manhwa.production_queue to service_role;
create policy "Owners read their queued series" on manhwa.production_queue
for select to authenticated using ((select auth.uid()) = owner_id);
create policy "Owners queue their series" on manhwa.production_queue
for insert to authenticated with check ((select auth.uid()) = owner_id and status = 'queued');
