-- Invented data for local use. Names, insurers and policies are fictional;
-- phones use the 555-01xx range reserved for fiction.
-- Runs at every local start: existing rows stay as they are, and new days get slots.

insert into hb.payer (payer_id, name, accepted) values
  ('demo_health', 'Demo Health', true),
  ('sample_care', 'Sample Care', true),
  ('test_mutual', 'Test Mutual', false)
on conflict do nothing;

insert into hb.provider (provider_id, name) values
  ('dr_demo', 'Dr. Demo'), ('dr_sample', 'Dr. Sample')
on conflict do nothing;

-- First visits on the next 10 weekdays, 8:00 to 17:00 clinic time (assumed New York).
insert into hb.slot (provider_id, visit_type, during)
select p.provider_id, 'first',
       tstzrange(s at time zone 'America/New_York', (s + interval '40 min') at time zone 'America/New_York')
from hb.provider p
cross join (
  select d from generate_series(1, 14) n
  cross join lateral (select (now() at time zone 'America/New_York')::date + n as d) x
  where extract(isodow from d) < 6
  order by d limit 10) days
cross join lateral generate_series(d + time '08:00', d + time '16:20', interval '40 min') s
on conflict do nothing;

insert into hb.staff (staff_id, provider_subject, display_name, is_test) values
  ('00000000-0000-4000-8000-000000000001', 'demo-support-1', 'Support One (demo)', true),
  ('00000000-0000-4000-8000-000000000002', 'demo-support-2', 'Support Two (demo)', true),
  ('00000000-0000-4000-8000-000000000003', 'demo-engineering', 'Engineering (demo)', true),
  ('00000000-0000-4000-8000-000000000004', 'demo-business', 'Business (demo)', true),
  ('00000000-0000-4000-8000-000000000005', 'demo-quality', 'Quality (demo)', true),
  ('00000000-0000-4000-8000-000000000006', 'demo-lead', 'Lead (demo)', true)
on conflict do nothing;
insert into hb.staff_role (staff_id, role) values
  ('00000000-0000-4000-8000-000000000001', 'support'),
  ('00000000-0000-4000-8000-000000000002', 'support'),
  ('00000000-0000-4000-8000-000000000003', 'engineering'),
  ('00000000-0000-4000-8000-000000000004', 'business'),
  ('00000000-0000-4000-8000-000000000005', 'quality'),
  ('00000000-0000-4000-8000-000000000006', 'support'),
  ('00000000-0000-4000-8000-000000000006', 'business'),
  ('00000000-0000-4000-8000-000000000006', 'quality'),
  ('00000000-0000-4000-8000-000000000006', 'engineering')
on conflict do nothing;

-- A registered patient, to try possible_duplicate.
insert into hb.patient (patient_id, first_name, last_name, dob, zip, phone, language) values
  ('00000000-0000-4000-8000-0000000000a1', 'Rosa', 'Ejemplo', '1975-03-09', '10001', '+12125550101', 'es')
on conflict do nothing;
insert into hb.policy (patient_id, payer_id, member_id) values
  ('00000000-0000-4000-8000-0000000000a1', 'demo_health', 'DH0001')
on conflict do nothing;

-- What the simulated insurer answers. No matching row = not_found.
create schema if not exists demo;
create table if not exists demo.payer_answer (
  payer_id  text not null references hb.payer,
  member_id text not null,
  last_name text not null,
  dob       date not null,
  result    text not null check (result in ('active', 'inactive', 'multiple', 'unavailable')),
  primary key (payer_id, member_id)
);
insert into demo.payer_answer values
  ('demo_health', 'DH0001', 'Ejemplo',  '1975-03-09', 'active'),
  ('demo_health', 'DH1001', 'Prueba',   '1990-01-15', 'active'),
  ('sample_care', 'SC1002', 'Sample',   '1984-07-22', 'active'),
  ('demo_health', 'DH1003', 'Inactiva', '1979-11-02', 'inactive'),
  ('sample_care', 'SC1004', 'Double',   '1968-05-30', 'multiple'),
  ('demo_health', 'DH1005', 'Caida',    '1995-09-12', 'unavailable'),
  ('test_mutual', 'TM1006', 'Outside',  '1988-02-18', 'active')
on conflict do nothing;
grant usage on schema demo to hb_agent;
grant select on demo.payer_answer to hb_agent;
