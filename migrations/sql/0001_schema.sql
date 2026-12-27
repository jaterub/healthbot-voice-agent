-- E1 schema: contracts v2 plus the console annex. Synthetic data only.
-- Never add columns for symptoms, history, diagnosis or conversation text.

create extension if not exists btree_gist;
create schema hb;

-- Lower case, trimmed, without Spanish accents: "PÉREZ " = "perez".
create function hb.norm(t text) returns text
language sql immutable strict parallel safe as
$$ select lower(translate(btrim(t), 'áéíóúüñÁÉÍÓÚÜÑ', 'aeiouunAEIOUUN')) $$;

-- Patients and insurance -----------------------------------------------------

create table hb.patient (
  patient_id uuid primary key default gen_random_uuid(),
  first_name text not null check (btrim(first_name) <> ''),
  last_name  text not null check (btrim(last_name) <> ''),
  dob        date not null,
  zip        text not null check (zip ~ '^\d{5}$'),
  phone      text not null check (phone ~ '^\+1\d{10}$'),
  language   text not null check (language in ('en', 'es')),
  created_at timestamptz not null default now()
);
-- Same name and birth date is a possible duplicate: enroll_patient maps it to needs_review.
create unique index patient_same_person
  on hb.patient (hb.norm(first_name), hb.norm(last_name), dob);
create index patient_last_name on hb.patient (hb.norm(last_name) text_pattern_ops);
create index patient_phone on hb.patient (phone);

create table hb.payer (
  payer_id text primary key,
  name     text not null unique,
  accepted boolean not null
);

create table hb.policy (
  policy_id  uuid primary key default gen_random_uuid(),
  patient_id uuid not null references hb.patient,
  payer_id   text not null references hb.payer,
  member_id  text not null check (member_id ~ '^[A-Z0-9]+$'),
  is_primary boolean not null default true,
  created_at timestamptz not null default now(),
  unique (payer_id, member_id),
  unique (policy_id, patient_id)
);
create unique index policy_one_primary on hb.policy (patient_id) where is_primary;

-- Conversations --------------------------------------------------------------

create table hb.conversation (
  call_ref       text primary key,
  channel        text not null default 'text' check (channel in ('text', 'voice')),
  language       text not null default 'en' check (language in ('en', 'es')),
  patient_id     uuid references hb.patient,   -- only after verify or enroll, never by similarity
  identity_fails int not null default 0 check (identity_fails >= 0),
  emergency_at   timestamptz,                  -- set once, never cleared
  started_at     timestamptz not null default now(),
  ended_at       timestamptz,
  outcome        text not null default 'abandoned'
    check (outcome in ('emergency', 'handed_off', 'callback', 'resolved', 'abandoned'))
);
create index conversation_patient on hb.conversation (patient_id);

create table hb.consent (
  call_ref    text not null references hb.conversation,
  kind        text not null check (kind in ('data_use', 'sms')),
  granted     boolean not null,
  recorded_at timestamptz not null default now(),
  primary key (call_ref, kind)
);

create table hb.coverage_check (
  check_id   uuid primary key default gen_random_uuid(),
  policy_id  uuid not null references hb.policy,
  call_ref   text references hb.conversation,
  result     text not null check (result in ('active', 'inactive', 'not_found', 'multiple', 'unavailable')),
  source     text not null check (source in ('simulated', 'payer', 'staff')),
  payer_ref  text,
  checked_at timestamptz not null default now()
);
create index coverage_latest on hb.coverage_check (policy_id, checked_at desc);

-- Stored result of each enroll_patient key, so a repeated request gets the same answer.
create table hb.enrollment (
  key        text primary key,
  call_ref   text not null references hb.conversation,
  result     text not null check (result in
    ('active', 'inactive', 'not_found', 'multiple', 'payer_not_accepted', 'needs_review', 'coverage_pending')),
  patient_id uuid references hb.patient,
  created_at timestamptz not null default now(),
  check ((patient_id is not null) = (result in ('active', 'coverage_pending')))
);

-- Scheduling -----------------------------------------------------------------

create table hb.provider (
  provider_id text primary key,
  name        text not null
);

create table hb.slot (
  slot_id     uuid primary key default gen_random_uuid(),
  provider_id text not null references hb.provider,
  visit_type  text not null check (visit_type in ('first', 'follow_up')),
  during      tstzrange not null,
  check (lower_inc(during) and not upper_inc(during)),
  check (upper(during) - lower(during) =
         case visit_type when 'first' then interval '40 min' else interval '20 min' end),
  unique (provider_id, visit_type, during),
  unique (slot_id, provider_id, visit_type, during)
);
create index slot_start on hb.slot (lower(during));

create table hb.appointment (
  appointment_id      uuid primary key default gen_random_uuid(),
  confirmation_number text not null unique
    default upper(substr(replace(gen_random_uuid()::text, '-', ''), 1, 8)),
  patient_id          uuid not null references hb.patient,
  slot_id             uuid not null,
  provider_id         text not null,
  visit_type          text not null,
  during              tstzrange not null,
  status              text not null default 'booked' check (status in ('booked', 'cancelled')),
  provisional         boolean not null default false,
  call_ref            text not null references hb.conversation,
  key                 text not null unique,
  created_at          timestamptz not null default now(),
  -- The copied columns always match the slot.
  foreign key (slot_id, provider_id, visit_type, during)
    references hb.slot (slot_id, provider_id, visit_type, during),
  -- Two live appointments of one provider never overlap. SQLSTATE 23P01 = slot_taken.
  constraint appointment_no_overlap
    exclude using gist (provider_id with =, during with &&) where (status = 'booked')
);
create index appointment_patient on hb.appointment (patient_id);

-- Staff ----------------------------------------------------------------------

create table hb.staff (
  staff_id         uuid primary key default gen_random_uuid(),
  provider_subject text not null unique,       -- id from the sign-in provider; no passwords here
  display_name     text not null,
  is_test          boolean not null default false,
  active           boolean not null default true,
  last_access      timestamptz
);

create table hb.staff_role (
  staff_id uuid not null references hb.staff,
  role     text not null check (role in ('support', 'business', 'quality', 'engineering', 'admin', 'general')),
  primary key (staff_id, role)
);

-- Cases ----------------------------------------------------------------------

create table hb.staff_case (
  case_id        uuid primary key default gen_random_uuid(),
  type           text not null check (type in ('callback', 'handoff', 'provisional', 'correction')),
  reason         text not null check (reason in (
    'no_insurance', 'third_party', 'minor', 'payer_not_accepted', 'coverage_inactive',
    'coverage_not_found', 'coverage_multiple', 'coverage_unavailable', 'possible_duplicate',
    'identity_failed', 'person_requested', 'clinical_question', 'distress',
    'possible_emergency', 'tool_down', 'other')),
  priority       text not null generated always as
    (case when reason = 'possible_emergency' then 'urgent' else 'normal' end) stored,
  call_ref       text not null,                -- no foreign key: a callback can arrive before its conversation
  patient_id     uuid references hb.patient,
  appointment_id uuid references hb.appointment,
  language       text not null check (language in ('en', 'es')),
  contact_name   text,
  phone          text,
  verified       boolean not null default false,
  tried          text[] not null default '{}' check (tried <@ array[
    'identity', 'enrollment', 'coverage', 'booking', 'change', 'cancellation',
    'correction', 'clinic_question', 'none']),
  missing        text[] not null default '{}' check (missing <@ array[
    'identity', 'coverage', 'appointment', 'correction', 'answer', 'contact_only']),
  created_at     timestamptz not null default now(),
  assigned_to    uuid references hb.staff,     -- "in progress" = open and assigned
  assigned_at    timestamptz,
  state          text not null default 'open' check (state in ('open', 'resolved')),
  outcome        text,
  resolved_by    uuid references hb.staff,
  resolved_at    timestamptz,
  unique (call_ref, type, reason),
  check ((type = 'provisional') <= (appointment_id is not null)),
  check ((assigned_to is null) = (assigned_at is null)),
  check (case state
    when 'open' then outcome is null and resolved_by is null and resolved_at is null
    else outcome is not null and resolved_by is not null and resolved_at is not null end),
  constraint case_outcome_valid check (outcome is null or case
    when type = 'provisional' then outcome in ('confirmed', 'cancelled')
    when type = 'correction'  then outcome in ('approved', 'rejected')
    when reason = 'no_insurance' then
      outcome in ('referred_official', 'self_pay', 'has_policy', 'declined', 'no_contact')
    when reason = 'possible_emergency' and phone is not null then outcome = 'contacted'
    else outcome in ('contacted', 'no_contact') end)
);
create index case_open on hb.staff_case (priority desc, created_at) where state = 'open';
create index case_patient on hb.staff_case (patient_id);

create table hb.case_event (
  event_id bigint generated always as identity primary key,
  case_id  uuid not null references hb.staff_case,
  action   text not null check (action in ('created', 'claimed', 'released', 'resolved')),
  staff_id uuid references hb.staff,           -- null = the system
  outcome  text,
  at       timestamptz not null default clock_timestamp(),
  check ((action = 'created') = (staff_id is null))
);
create index case_event_case on hb.case_event (case_id, event_id);

-- The history writes itself, so nobody can change a case without leaving a trace.
-- The service runs: select set_config('hb.staff_id', '<staff_id>', true) in each transaction.
create function hb.case_history() returns trigger
language plpgsql security definer set search_path = pg_catalog, hb as $$
declare actor uuid := nullif(current_setting('hb.staff_id', true), '')::uuid;
begin
  if tg_op = 'INSERT' then
    if new.state <> 'open' or new.assigned_to is not null then
      raise exception 'a case starts open and unassigned' using errcode = 'check_violation';
    end if;
    insert into case_event (case_id, action) values (new.case_id, 'created');
    return new;
  end if;
  if old.state = 'resolved' then
    raise exception 'a resolved case cannot change' using errcode = 'check_violation';
  end if;
  if actor is null then
    raise exception 'hb.staff_id is not set' using errcode = 'check_violation';
  end if;
  if new.state = 'resolved' then
    if new.resolved_by <> actor or coalesce(old.assigned_to, actor) <> actor then
      raise exception 'case is claimed by someone else' using errcode = 'check_violation';
    end if;
    insert into case_event (case_id, action, staff_id, outcome) values (new.case_id, 'resolved', actor, new.outcome);
  elsif old.assigned_to is null and new.assigned_to is not null then
    if new.assigned_to <> actor then
      raise exception 'staff can only claim for themselves' using errcode = 'check_violation';
    end if;
    insert into case_event (case_id, action, staff_id) values (new.case_id, 'claimed', actor);
  elsif old.assigned_to is not null and new.assigned_to is null then
    insert into case_event (case_id, action, staff_id) values (new.case_id, 'released', actor);
  elsif old.assigned_to is distinct from new.assigned_to then
    raise exception 'release the case before claiming it' using errcode = 'check_violation';
  end if;
  return new;
end $$;
create trigger case_history after insert or update on hb.staff_case
  for each row execute function hb.case_history();

-- Access log and run log -----------------------------------------------------

create table hb.access_log (
  access_id   bigint generated always as identity primary key,
  staff_id    uuid references hb.staff,        -- null = unknown user, access denied
  role        text,
  action      text not null check (action in
    ('list_patients', 'get_patient', 'list_cases', 'claim_case', 'release_case', 'resolve_case')),
  patient_id  uuid,
  case_id     uuid,
  search_type text check (search_type in ('last_name', 'phone', 'confirmation_number')),
  result      text not null,
  at          timestamptz not null default now()
);
create index access_patient on hb.access_log (patient_id, at desc);

-- One run per conversation or test case. Test cases write their patients and appointments in a
-- separate database with this same schema, so call_ref has no foreign key.
create table hb.run (
  run_id           uuid primary key,
  call_ref         text not null,
  origin           text not null check (origin in ('test', 'chat')),
  use_case         text,
  graph_version    text not null,
  started_at       timestamptz not null default now(),
  ended_at         timestamptz,
  status           text not null default 'running'
    check (status in ('running', 'ok', 'handed_off', 'failed', 'blocked')),
  result           text check (result ~ '^[a-z_]{1,40}$'),
  matched_expected boolean,
  incomplete       boolean not null default false,  -- a step could not be saved
  check ((origin = 'test') = (use_case is not null)),
  check ((status = 'running') = (ended_at is null))
);
create index run_recent on hb.run (started_at desc);
create index run_call on hb.run (call_ref);

-- One row per executed node. Codes and references only, never patient data or text.
create table hb.run_step (
  run_id           uuid not null references hb.run,
  seq              int not null check (seq > 0),
  call_ref         text not null,
  turn             int not null check (turn >= 0),
  node             text not null check (node ~ '^[a-z_]{1,40}$'),
  technical_status text not null check (technical_status in ('ok', 'unavailable', 'unconfirmed')),
  business_result  text check (business_result ~ '^[a-z_]{1,40}$'),
  phase_from       text check (phase_from ~ '^[a-z_]{1,40}$'),
  phase_to         text check (phase_to ~ '^[a-z_]{1,40}$'),
  error_type       text check (error_type ~ '^[a-z_]{1,40}$'),
  started_at       timestamptz not null,
  duration_ms      int not null check (duration_ms >= 0),
  attempts         int not null default 1 check (attempts > 0),
  model            text,
  input_tokens     int check (input_tokens >= 0),
  output_tokens    int check (output_tokens >= 0),
  primary key (run_id, seq),
  check (node = 'assistant' or (model is null and input_tokens is null and output_tokens is null))
);

create function hb.append_only() returns trigger language plpgsql as
$$ begin raise exception '% is append-only', tg_table_name using errcode = 'insufficient_privilege'; end $$;
create trigger append_only before update or delete or truncate on hb.case_event
  for each statement execute function hb.append_only();
create trigger append_only before update or delete or truncate on hb.access_log
  for each statement execute function hb.append_only();
create trigger append_only before update or delete or truncate on hb.coverage_check
  for each statement execute function hb.append_only();
create trigger append_only before update or delete or truncate on hb.run_step
  for each statement execute function hb.append_only();

-- Permissions ----------------------------------------------------------------
-- Group roles without login. Each service connects with its own user, member of one of them.

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'hb_agent') then create role hb_agent nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'hb_console') then create role hb_console nologin; end if;
end $$;

grant usage on schema hb to hb_agent, hb_console;

grant select on hb.patient, hb.payer, hb.policy, hb.conversation, hb.consent, hb.coverage_check,
  hb.enrollment, hb.provider, hb.slot, hb.appointment to hb_agent;
grant insert on hb.patient, hb.policy, hb.conversation, hb.consent, hb.coverage_check,
  hb.enrollment, hb.appointment, hb.staff_case, hb.run, hb.run_step to hb_agent;
grant select (run_id) on hb.run to hb_agent;
grant update (ended_at, status, result, matched_expected, incomplete) on hb.run to hb_agent;
grant select (case_id, call_ref, type, reason) on hb.staff_case to hb_agent;
grant update (patient_id, identity_fails, emergency_at, language, ended_at, outcome) on hb.conversation to hb_agent;
grant update (granted, recorded_at) on hb.consent to hb_agent;
grant update (status) on hb.appointment to hb_agent;

grant select on all tables in schema hb to hb_console;
grant insert on hb.access_log, hb.coverage_check to hb_console;
grant update (assigned_to, assigned_at, state, outcome, resolved_by, resolved_at) on hb.staff_case to hb_console;
grant update (status, provisional) on hb.appointment to hb_console;
grant update (last_access) on hb.staff to hb_console;
