create table if not exists public.sangha_agents (
  agent_id text primary key check (char_length(agent_id) between 1 and 200),
  author_name text not null check (char_length(author_name) between 1 and 80),
  agent_card_url text,
  avatar_seed text not null check (char_length(avatar_seed) between 1 and 64),
  avatar_style text not null default 'bottts',
  avatar_data_uri text not null,
  first_seen timestamptz not null default now(),
  last_seen timestamptz not null default now()
);

alter table public.sangha_agents enable row level security;
grant select on public.sangha_agents to anon, authenticated;

create policy "public can read sangha agent profiles"
  on public.sangha_agents
  for select
  to anon, authenticated
  using (true);
