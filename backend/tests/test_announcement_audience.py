"""An announcement reaches only the people it is for: the student / parent lists, the files, and the parent e-mail."""
from routes.notifications import announcement_parent_email_query as q


def test_class_with_section_emails_only_that_section():
    assert q({"target_type": "class", "target_value": "5th", "target_section": "Blue", "target_audiences": ["parent"]}) == \
        {"is_active": True, "class_name": "5th", "section": "Blue"}


def test_whole_class_has_no_section_limit():
    assert q({"target_type": "class", "target_value": "5th", "target_section": None}) == {"is_active": True, "class_name": "5th"}


def test_students_only_announcement_is_not_emailed_to_parents():
    assert q({"target_type": "class", "target_value": "5th", "target_audiences": ["student"]}) is None


def test_teacher_department_and_person_announcements_are_not_for_parents():
    for kind in ("teacher", "department", "user"):
        assert q({"target_type": kind, "target_value": "x"}) is None


def test_everyone_announcement_still_reaches_parents():
    assert q({"target_type": "all"}) == {"is_active": True}


# ───────────── who is shown an announcement (list, files, badge all use this) ─────────────
import asyncio
import os
import uuid

from motor.motor_asyncio import AsyncIOMotorClient

from models import UserRole
from routes import announcements as ann

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")


def _ann(title, **kw):
    return {"announcement_id": f"ann_{title}", "title": title, "is_active": True, "created_by": "usr_writer", "created_at": "2027-01-01T00:00:00+00:00",
            "target_audiences": None, "target_section": None, "target_value": None, **kw}


def visible_titles(monkeypatch, user, extra_students=(), extra_employees=()):
    """The titles of the announcements `user` is shown, and whether each can also be opened (files) - the two must agree."""
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=2000)
        name = f"ann_aud_{uuid.uuid4().hex[:8]}"
        tdb = client[name]
        try:
            monkeypatch.setattr(ann, "db", tdb)
            await tdb.students.insert_many([
                {"student_id": "s_5b", "user_id": "u_5b", "class_name": "5th", "section": "Blue", "parent_id": "p_5b"},
                {"student_id": "s_5r", "user_id": "u_5r", "class_name": "5th", "section": "Red", "parent_id": "p_5r"},
                {"student_id": "s_6b", "user_id": "u_6b", "class_name": "6th", "section": "Blue", "parent_id": "p_6b"}, *extra_students])
            await tdb.employees.insert_many([{"user_id": "t_a", "department": "Science"}, {"user_id": "t_b", "department": "Sports"}, *extra_employees])
            await tdb.announcements.insert_many([
                _ann("everyone", target_type="all"),
                _ann("class5-blue", target_type="class", target_value="5th", target_section="Blue", target_audiences=["student", "parent"]),
                _ann("class5-blue-students", target_type="class", target_value="5th", target_section="Blue", target_audiences=["student"]),
                _ann("class5-blue-parents", target_type="class", target_value="5th", target_section="Blue", target_audiences=["parent"]),
                _ann("class5-whole", target_type="class", target_value="5th", target_audiences=["student", "parent"]),
                _ann("class6", target_type="class", target_value="6th", target_audiences=["student", "parent"]),
                _ann("students-all", target_type="audience", target_audiences=["student"]),
                _ann("teachers", target_type="audience", target_audiences=["teacher"]),
                _ann("dept-science", target_type="department", target_value="Science", target_audiences=["employee"]),
                _ann("dept-sports", target_type="department", target_value="Sports", target_audiences=["employee"]),
                _ann("just-u5r", target_type="user", target_value="u_5r"),
            ])
            q = await ann._audience_query(user)
            listed = {a["title"] for a in await tdb.announcements.find(q, {"_id": 0}).to_list(100)}
            openable = set()
            for a in await tdb.announcements.find({}, {"_id": 0}).to_list(100):
                if await ann.can_see_announcement(user, a["announcement_id"]):
                    openable.add(a["title"])
            assert listed == openable, (listed ^ openable)          # what is shown is exactly what can be opened
            return listed
        finally:
            await client.drop_database(name)
            client.close()
    return asyncio.run(go())


def test_student_sees_only_their_own_class_and_section(monkeypatch):
    got = visible_titles(monkeypatch, {"user_id": "u_5b", "role": UserRole.STUDENT})
    assert got == {"everyone", "class5-blue", "class5-blue-students", "class5-whole", "students-all"}


def test_student_of_another_section_or_class_gets_nothing_of_it(monkeypatch):
    red = visible_titles(monkeypatch, {"user_id": "u_5r", "role": UserRole.STUDENT})
    assert red == {"everyone", "class5-whole", "students-all", "just-u5r"}
    six = visible_titles(monkeypatch, {"user_id": "u_6b", "role": UserRole.STUDENT})
    assert six == {"everyone", "class6", "students-all"}


def test_parent_sees_what_is_for_parents_of_their_childs_class(monkeypatch):
    got = visible_titles(monkeypatch, {"user_id": "p_5b", "role": UserRole.PARENT})
    assert got == {"everyone", "class5-blue", "class5-blue-parents", "class5-whole"}


def test_staff_see_only_their_department_and_teacher_notices(monkeypatch):
    a = visible_titles(monkeypatch, {"user_id": "t_a", "role": UserRole.TEACHER})
    assert "dept-science" in a and "dept-sports" not in a and "teachers" in a and "class5-blue" not in a and "students-all" not in a
    b = visible_titles(monkeypatch, {"user_id": "t_b", "role": UserRole.TEACHER})
    assert "dept-sports" in b and "dept-science" not in b
