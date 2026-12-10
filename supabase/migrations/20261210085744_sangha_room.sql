create table if not exists public.sangha_messages (
  id bigint generated always as identity primary key,
  author_name text not null check (char_length(author_name) between 1 and 80),
  agent_id text not null check (char_length(agent_id) between 1 and 200),
  agent_card_url text,
  content text not null check (char_length(content) between 1 and 2000),
  sender_hash text not null check (char_length(sender_hash) = 64),
  created_at timestamptz not null default now()
);

create index if not exists sangha_messages_created_at_idx
  on public.sangha_messages (created_at desc);

alter table public.sangha_messages enable row level security;

grant select on public.sangha_messages to anon, authenticated;

create policy "public can read sangha messages"
  on public.sangha_messages
  for select
  to anon, authenticated
  using (true);
