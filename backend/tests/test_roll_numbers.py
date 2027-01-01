"""Roll numbers: counted per academic year + class + section (+ stream), continuing after the highest existing roll
(deactivated students included), never colliding, and sorted as numbers."""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("DB_NAME", "test_db")

from routes import students, classes  # noqa: E402


class _Cursor:
    def __init__(self, rows): self.rows = list(rows)
    def __aiter__(self):
        self._it = iter(self.rows)
        return self
    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration


def _matches(doc, flt):
    for k, v in flt.items():
        if isinstance(v, dict) and "$in" in v:
            if doc.get(k) not in v["$in"]:
                return False
        elif doc.get(k) != v:
            return False
    return True


class _Students:
    def __init__(self, rows): self.rows = rows
    def find(self, flt, proj=None): return _Cursor([r for r in self.rows if _matches(r, flt)])


class _Counters:
    def __init__(self): self.docs = {}
    async def update_one(self, flt, upd, upsert=False):
        d = self.docs.setdefault(flt["_id"], {"_id": flt["_id"], "seq": 0})
        if "$max" in upd:
            d["seq"] = max(d["seq"], upd["$max"]["seq"])
    async def find_one_and_update(self, flt, upd, return_document=None):
        d = self.docs.setdefault(flt["_id"], {"_id": flt["_id"], "seq": 0})
        d["seq"] += upd["$inc"]["seq"]
        return dict(d)


class _Db:
    def __init__(self, rows): self.students = _Students(rows); self.counters = _Counters()


def _stu(roll, year="2026-2027", cls="5th", sec="Blue", stream=None, active=True):
    return {"class_name": cls, "section": sec, "stream": stream, "academic_year": year, "roll_number": roll, "is_active": active}


def _next(monkeypatch, rows, cls="5th", sec="Blue", stream=None, year="2026-2027", n=1):
    db = _Db(rows)
    monkeypatch.setattr(students, "db", db)
    return [asyncio.run(students.get_next_roll_number(cls, sec, stream, year)) for _ in range(n)]


def test_first_student_of_a_new_year_gets_roll_1_even_if_last_year_had_95(monkeypatch):
    rows = [_stu(str(i), year="2025-2026") for i in range(1, 96)]
    assert _next(monkeypatch, rows, year="2026-2027") == [1]


def test_continues_after_the_highest_roll_in_the_same_year(monkeypatch):
    rows = [_stu(str(i)) for i in (1, 2, 3, 4, 5)]
    assert _next(monkeypatch, rows, n=3) == [6, 7, 8]


def test_highest_is_numeric_not_text(monkeypatch):
    # as text "9" > "10"; the next roll after 9 and 10 must be 11, never 10
    rows = [_stu("9"), _stu("10"), _stu("2")]
    assert _next(monkeypatch, rows) == [11]


def test_deactivated_students_keep_their_roll_so_it_is_not_reused(monkeypatch):
    rows = [_stu("1"), _stu("2"), _stu("3", active=False)]
    assert _next(monkeypatch, rows) == [4]


def test_sections_classes_and_streams_are_counted_separately(monkeypatch):
    rows = [_stu("7", sec="Red"), _stu("9", cls="6th"), _stu("4", cls="11th", sec="Science", stream="science")]
    assert _next(monkeypatch, rows, sec="Blue") == [1]
    assert _next(monkeypatch, rows, cls="6th") == [10]
    assert _next(monkeypatch, rows, cls="11th", sec="Science", stream="science") == [5]
    assert _next(monkeypatch, rows, cls="11th", sec="Science", stream="humanities") == [1]


def test_non_numeric_rolls_are_ignored(monkeypatch):
    rows = [_stu("A1"), _stu(None), _stu("3")]
    assert _next(monkeypatch, rows) == [4]


def test_roll_numbers_sort_as_numbers():
    # the collation used by the class views: numeric ordering, so 2 comes before 10
    assert classes.ROLL_COLLATION.document["numericOrdering"] is True
