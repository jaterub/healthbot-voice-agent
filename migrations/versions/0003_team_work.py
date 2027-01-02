"""conversation text, reviews, issues between teams and their messages"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        -- What was said. Written only after the patient agrees, and only where the setting allows it.
        -- No foreign key: the text is saved in the background and may arrive before its conversation.
        create table hb.message (
          message_id bigint generated always as identity primary key,
          call_ref   text not null,
          turn       int not null check (turn >= 0),
          author     text not null check (author in ('patient', 'assistant')),
          body       text not null,
          at         timestamptz not null default clock_timestamp()
        );
        create index message_call on hb.message (call_ref, message_id);

        -- Details the patient gave in a conversation, to hide them from everyone but support.
        create table hb.private_value (
          call_ref text not null,
          value    text not null check (value <> ''),
          primary key (call_ref, value)
        );

        -- Did the assistant communicate well at this node? The latest opinion counts.
        create table hb.review (
          call_ref    text not null,
          node        text not null check (node ~ '^[a-z_]{1,40}$'),
          verdict     text not null check (verdict in ('clear', 'problem')),
          reviewed_by uuid not null references hb.staff,
          reviewed_at timestamptz not null default now(),
          primary key (call_ref, node)
        );

        -- Work between teams. Anything that needs to call a patient stays in hb.staff_case.
        create table hb.issue (
          issue_id    int generated always as identity (start with 101) primary key,
          kind        text not null check (kind in ('technical', 'communication', 'change')),
          title       text not null check (length(title) between 4 and 120),
          call_ref    text,
          node        text check (node ~ '^[a-z_]{1,40}$'),
          priority    text not null default 'normal' check (priority in ('normal', 'high')),
          state       text not null default 'open' check (state in ('open', 'resolved')),
          outcome     text check (outcome in ('fixed', 'rule_changed', 'known_limit', 'not_a_problem')),
          created_by  uuid not null references hb.staff,
          created_at  timestamptz not null default now(),
          assigned_to uuid references hb.staff,
          resolved_by uuid references hb.staff,
          resolved_at timestamptz,
          check ((state = 'resolved') = (outcome is not null and resolved_by is not null and resolved_at is not null))
        );
        create index issue_call on hb.issue (call_ref);

        -- One message belongs to one place: a node of a call, or an issue.
        create table hb.team_message (
          team_message_id bigint generated always as identity primary key,
          call_ref text,
          node     text check (node ~ '^[a-z_]{1,40}$'),
          issue_id int references hb.issue,
          staff_id uuid not null references hb.staff,
          body     text not null check (length(body) between 1 and 1000),
          at       timestamptz not null default clock_timestamp(),
          check ((issue_id is null) = (call_ref is not null)),
          check ((call_ref is null) = (node is null))
        );
        create index team_message_node on hb.team_message (call_ref, node);
        create index team_message_issue on hb.team_message (issue_id);
        create trigger append_only before update or delete or truncate on hb.team_message
          for each statement execute function hb.append_only();

        alter table hb.access_log drop constraint access_log_action_check;
        alter table hb.access_log add constraint access_log_action_check check (action in
          ('list_patients', 'get_patient', 'list_cases', 'claim_case', 'release_case', 'resolve_case', 'get_call'));
        alter table hb.access_log add column call_ref text;

        grant insert on hb.message, hb.private_value to hb_agent;
        grant select on hb.private_value to hb_agent;  -- needed by "on conflict"
        grant select on hb.message, hb.private_value, hb.review, hb.issue, hb.team_message to hb_console;
        grant insert on hb.review, hb.issue, hb.team_message to hb_console;
        grant update (verdict, reviewed_by, reviewed_at) on hb.review to hb_console;
        grant update (assigned_to, state, outcome, resolved_by, resolved_at) on hb.issue to hb_console;
    """)


def downgrade() -> None:
    op.execute("""
        drop table hb.team_message, hb.issue, hb.review, hb.private_value, hb.message;
        alter table hb.access_log disable trigger append_only;
        delete from hb.access_log where action = 'get_call';
        alter table hb.access_log enable trigger append_only;
        alter table hb.access_log drop column call_ref;
        alter table hb.access_log drop constraint access_log_action_check;
        alter table hb.access_log add constraint access_log_action_check check (action in
          ('list_patients', 'get_patient', 'list_cases', 'claim_case', 'release_case', 'resolve_case'));
    """)
