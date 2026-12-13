alter table manhwa.production_queue
  add column if not exists part_min integer check (part_min between 1 and 120),
  add column if not exists part_max integer check (part_max between part_min and 120),
  add column if not exists release_mode text check (release_mode in ('parts_and_full','full_only')),
  add column if not exists video_height integer check (video_height in (720,1080)),
  add column if not exists editorial jsonb
    check (jsonb_typeof(editorial) = 'object' and length(editorial::text) <= 3200);

grant insert (part_min,part_max,release_mode,video_height,editorial) on manhwa.production_queue to authenticated;

create or replace function manhwa.edit_production_project(
  job uuid, label text, minimum integer, maximum integer, mode text, closing text,messages jsonb)
returns boolean language sql security definer set search_path = pg_catalog, manhwa as $$
  with changed as (
    update manhwa.production_queue
    set title=label, part_min=minimum, part_max=maximum,
        target_minutes=round((minimum+maximum)/2.0), release_mode=mode, closing_message=closing, editorial=messages
    where id=job and owner_id=(select auth.uid()) and status in ('queued','paused')
      and char_length(label) between 1 and 150
      and minimum between 1 and maximum and maximum <= 120
      and mode in ('parts_and_full','full_only')
    returning id
  ) select exists (select 1 from changed);
$$;
revoke all on function manhwa.edit_production_project(uuid,text,integer,integer,text,text,jsonb) from public,anon;
grant execute on function manhwa.edit_production_project(uuid,text,integer,integer,text,text,jsonb) to authenticated;
