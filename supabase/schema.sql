create table if not exists public.relay_requests (
  request_id uuid primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  payload jsonb not null,
  response jsonb,
  created_at timestamptz not null default now(),
  completed_at timestamptz,
  constraint relay_request_payload_size check (octet_length(payload::text) <= 10485760)
);

create index if not exists relay_requests_pending_idx
  on public.relay_requests (created_at)
  where response is null;

create table if not exists public.relay_sessions (
  user_id uuid primary key references auth.users(id) on delete cascade,
  device_id text not null,
  name text not null,
  kind text not null,
  expires_at_ms bigint not null
);

create table if not exists public.relay_status (
  status_id text primary key check (status_id = 'agent'),
  online boolean not null default false,
  updated_at timestamptz not null default now()
);

create or replace function public.relay_session_is_live(p_user_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select p_user_id = auth.uid()
    and exists (
      select 1
      from public.relay_sessions s
      where s.user_id = p_user_id
        and s.expires_at_ms > (extract(epoch from now()) * 1000)::bigint
    );
$$;

alter table public.relay_requests enable row level security;
alter table public.relay_sessions enable row level security;
alter table public.relay_status enable row level security;

revoke all on public.relay_requests from anon, authenticated;
revoke all on public.relay_sessions from anon, authenticated;
revoke all on public.relay_status from anon, authenticated;
grant usage on schema public to authenticated, service_role;
grant select, insert, delete on public.relay_requests to authenticated;
grant select on public.relay_status to authenticated;
grant all on public.relay_requests, public.relay_sessions, public.relay_status to service_role;
revoke all on function public.relay_session_is_live(uuid) from public, anon;
grant execute on function public.relay_session_is_live(uuid) to authenticated, service_role;

drop policy if exists relay_requests_select_own on public.relay_requests;
create policy relay_requests_select_own
  on public.relay_requests for select to authenticated
  using (user_id = (select auth.uid()));

drop policy if exists relay_requests_insert_own_anonymous on public.relay_requests;
create policy relay_requests_insert_own_anonymous
  on public.relay_requests for insert to authenticated
  with check (
    user_id = (select auth.uid())
    and (select auth.jwt() ->> 'is_anonymous') = 'true'
    and (
      (payload ->> 'kind' = 'http' and payload ->> 'path' in ('/api/auth/login', '/api/auth/pair'))
      or public.relay_session_is_live((select auth.uid()))
    )
  );

drop policy if exists relay_requests_delete_own on public.relay_requests;
create policy relay_requests_delete_own
  on public.relay_requests for delete to authenticated
  using (user_id = (select auth.uid()));

drop policy if exists relay_status_select_authenticated on public.relay_status;
create policy relay_status_select_authenticated
  on public.relay_status for select to authenticated
  using (true);
