"""E1 database rules, checked against a new database."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import errors

URL = ""
ONE, TWO = (f"00000000-0000-4000-8000-00000000000{n}" for n in (1, 2))


@pytest.fixture(scope="module", autouse=True)
def schema(shared_demo_database):
    global URL
    URL = shared_demo_database


def run(role, *steps, staff=None):
    """Run the steps in one transaction with a role; return the rows of the last one."""
    with psycopg.connect(URL) as c:
        c.execute(f"set role {role}")
        if staff:
            c.execute("select set_config('hb.staff_id', %s, true)", [staff])
        for sql, args in steps:
            cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else cur.rowcount


def conversation():
    ref = f"t-{uuid.uuid4()}"
    run("hb_agent", ("insert into hb.conversation (call_ref) values (%s)", [ref]))
    return ref


def patient(last=None, first="Ana", dob="1990-01-15"):
    last = last or "P" + uuid.uuid4().hex
    return run("hb_agent", (
        "insert into hb.patient (first_name, last_name, dob, zip, phone, language) "
        "values (%s, %s, %s, '10001', '+12125550110', 'es') returning patient_id", [first, last, dob]))[0][0]


def slots(n):
    return [r[0] for r in run("hb_agent", (
        "select slot_id from hb.slot s where not exists (select 1 from hb.appointment a "
        "where a.provider_id = s.provider_id and a.during && s.during and a.status = 'booked') "
        "order by lower(during), provider_id limit %s", [n]))]


def book(pat, ref, slot, key=None):
    return run("hb_agent", (
        "insert into hb.appointment (patient_id, slot_id, provider_id, visit_type, during, call_ref, key) "
        "select %s, slot_id, provider_id, visit_type, during, %s, %s from hb.slot where slot_id = %s "
        "returning confirmation_number", [pat, ref, key or str(uuid.uuid4()), slot]))[0][0]


def new_case(reason="no_insurance", phone="+12125550111", type_="callback"):
    cid = uuid.uuid4()
    run("hb_agent", (
        "insert into hb.staff_case (case_id, type, reason, call_ref, language, contact_name, phone) "
        "values (%s, %s, %s, %s, 'es', 'Persona Ficticia', %s)", [cid, type_, reason, str(cid), phone]))
    return cid


def claim(cid, staff):
    return run("hb_console", (
        "update hb.staff_case set assigned_to = %s, assigned_at = now() "
        "where case_id = %s and state = 'open' and assigned_to is null", [staff, cid]), staff=staff)


def release(cid, staff):
    return run("hb_console", (
        "update hb.staff_case set assigned_to = null, assigned_at = null "
        "where case_id = %s and state = 'open' and assigned_to is not null", [cid]), staff=staff)


def resolve(cid, staff, outcome):
    return run("hb_console", (
        "update hb.staff_case set state = 'resolved', outcome = %s, resolved_by = %s, resolved_at = now() "
        "where case_id = %s and state = 'open'", [outcome, staff, cid]), staff=staff)


def history(cid):
    return [r[0] for r in run("hb_console", (
        "select action from hb.case_event where case_id = %s order by event_id", [cid]))]


def test_new_patient_gets_an_appointment():
    ref, pat = conversation(), patient()
    pol = run("hb_agent", ("insert into hb.policy (patient_id, payer_id, member_id) "
                           "values (%s, 'demo_health', 'DH1001') returning policy_id", [pat]))[0][0]
    run("hb_agent",
        ("insert into hb.consent (call_ref, kind, granted) values (%s, 'data_use', true)", [ref]),
        ("insert into hb.coverage_check (policy_id, call_ref, result, source) "
         "values (%s, %s, 'active', 'simulated')", [pol, ref]),
        ("insert into hb.enrollment (key, call_ref, result, patient_id) values (%s, %s, 'active', %s)",
         [str(uuid.uuid4()), ref, pat]),
        ("update hb.conversation set patient_id = %s, outcome = 'resolved' where call_ref = %s", [pat, ref]))
    assert len(book(pat, ref, slots(1)[0])) == 8


def test_uninsured_patient_case_is_claimed_and_closed():
    cid = new_case()
    assert claim(cid, ONE) == 1
    assert resolve(cid, ONE, "referred_official") == 1
    assert history(cid) == ["created", "claimed", "resolved"]


def test_twenty_bookings_of_one_slot_leave_one():
    ref, pat, slot = conversation(), patient(), slots(1)[0]

    def attempt(_):
        try:
            return bool(book(pat, ref, slot))
        except (errors.ExclusionViolation, errors.DeadlockDetected):
            return False

    with ThreadPoolExecutor(20) as pool:
        assert sum(pool.map(attempt, range(20))) == 1


def test_overlap_of_different_visit_types_is_rejected():
    ref, pat, slot = conversation(), patient(), slots(1)[0]
    with psycopg.connect(URL) as c:
        half = c.execute(
            "insert into hb.slot (provider_id, visit_type, during) select provider_id, 'follow_up', "
            "tstzrange(lower(during) + interval '10 min', lower(during) + interval '30 min') "
            "from hb.slot where slot_id = %s returning slot_id", [slot]).fetchone()[0]
    book(pat, ref, slot)
    with pytest.raises(errors.ExclusionViolation):
        book(pat, ref, half)


def test_repeated_key_and_cancelled_slot():
    ref, pat = conversation(), patient()
    a, b = slots(2)
    book(pat, ref, a, "same-key")
    with pytest.raises(errors.UniqueViolation):
        book(pat, ref, b, "same-key")
    run("hb_agent", ("update hb.appointment set status = 'cancelled' where slot_id = %s", [a]))
    assert book(pat, ref, a)


def test_possible_duplicate_ignores_case_accents_and_zip():
    with pytest.raises(errors.UniqueViolation):
        patient(first="ROSA", last="Éjemplo ", dob="1975-03-09")


def test_only_one_person_claims_a_case():
    cid = new_case()
    with ThreadPoolExecutor(10) as pool:
        assert sum(pool.map(lambda i: claim(cid, (ONE, TWO)[i % 2]), range(10))) == 1
    assert history(cid) == ["created", "claimed"]


def test_another_person_can_release_but_not_resolve():
    cid = new_case()
    claim(cid, ONE)
    with pytest.raises(errors.CheckViolation):
        resolve(cid, TWO, "declined")
    assert release(cid, TWO) == 1
    assert claim(cid, TWO) == 1
    assert resolve(cid, TWO, "self_pay") == 1
    assert resolve(cid, ONE, "declined") == 0
    assert history(cid) == ["created", "claimed", "released", "claimed", "resolved"]


@pytest.mark.parametrize("reason, phone, outcome, valid", [
    ("no_insurance", "+12125550111", "contacted", False),
    ("person_requested", "+12125550111", "self_pay", False),
    ("possible_emergency", "+12125550111", "no_contact", False),
    ("possible_emergency", "+12125550111", "contacted", True),
    ("possible_emergency", None, "no_contact", True),
])
def test_outcomes(reason, phone, outcome, valid):
    cid = new_case(reason, phone)
    if valid:
        assert resolve(cid, ONE, outcome) == 1
    else:
        with pytest.raises(errors.CheckViolation):
            resolve(cid, ONE, outcome)


def test_a_change_without_staff_is_rejected():
    cid = new_case()
    with pytest.raises(errors.CheckViolation):
        run("hb_console", ("update hb.staff_case set assigned_to = %s, assigned_at = now() "
                           "where case_id = %s", [ONE, cid]))


@pytest.mark.parametrize("role, sql", [
    ("hb_agent", "select * from hb.staff"),
    ("hb_agent", "select * from hb.access_log"),
    ("hb_agent", "select phone from hb.staff_case"),
    ("hb_agent", "update hb.staff_case set state = 'resolved'"),
    ("hb_agent", "delete from hb.patient"),
    ("hb_console", "update hb.patient set last_name = 'X'"),
    ("hb_console", "insert into hb.case_event (case_id, action) values (gen_random_uuid(), 'created')"),
    ("hb_console", "delete from hb.access_log"),
])
def test_permission_denied(role, sql):
    with pytest.raises(errors.InsufficientPrivilege):
        run(role, (sql, None))


@pytest.mark.parametrize("table", ["case_event", "access_log", "coverage_check", "run_step"])
def test_append_only_even_for_the_owner(table):
    with psycopg.connect(URL) as c, pytest.raises(errors.InsufficientPrivilege):
        c.execute(f"delete from hb.{table}")


def test_a_callback_with_a_corrected_phone_is_not_lost():
    ref = str(uuid.uuid4())
    sql = ("insert into hb.staff_case (type, reason, call_ref, language, phone) "
           "values ('callback', 'other', %s, 'en', %s) on conflict do nothing")
    phones = ("+12125550111", "+12125550111", "+12125550122", None, None)
    assert [run("hb_agent", (sql, [ref, phone])) for phone in phones] == [1, 0, 1, 1, 0]


def test_free_text_does_not_enter_cases_or_run_log():
    with pytest.raises(errors.CheckViolation):
        run("hb_agent", ("insert into hb.staff_case (type, reason, call_ref, language, tried) "
                         "values ('callback', 'other', 'x', 'en', array['chest pain'])", None))
    for result, valid in (("booked", True), ("My chest hurts", False)):
        rid = uuid.uuid4()
        steps = (
            ("insert into hb.run (run_id, call_ref, origin, graph_version) values (%s, 'x', 'chat', '1')", [rid]),
            ("insert into hb.run_step (run_id, seq, call_ref, turn, node, technical_status, business_result, "
             "started_at, duration_ms) values (%s, 1, 'x', 1, 'book_appointment', 'ok', %s, now(), 5)", [rid, result]),
            ("update hb.run set status = 'ok', ended_at = now() where run_id = %s", [rid]))
        if valid:
            assert run("hb_agent", *steps) == 1
        else:
            with pytest.raises(errors.CheckViolation):
                run("hb_agent", *steps)


def test_demo_slots():
    n, days, first, last = run("hb_agent", (
        "select count(*), count(distinct (lower(during) at time zone 'America/New_York')::date), "
        "min((lower(during) at time zone 'America/New_York')::time)::text, "
        "max((upper(during) at time zone 'America/New_York')::time)::text "
        "from hb.slot where visit_type = 'first'", None))[0]
    assert (n, days, first, last) == (260, 10, "08:00:00", "16:40:00")
