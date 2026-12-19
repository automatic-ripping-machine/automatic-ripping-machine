"""Title Search and Custom Title show the job's title/year as placeholders, not pre-filled values.

Pre-filled values had to be cleared before typing; placeholders give the same hint and leave the
box empty. The search results page is the exception: it keeps the user's own query filled in so a
search can be refined.
"""
import datetime
from html.parser import HTMLParser

import pytest


@pytest.fixture
def ui(monkeypatch):
    from arm.ui import app, db, utils as ui_utils
    import arm.ui.routes  # noqa: F401 -- register the blueprints as runui does

    monkeypatch.setattr(ui_utils, "metadata_selector", lambda *args, **kwargs: None)
    with app.app_context():
        db.create_all()
        app.config.update(TESTING=True, LOGIN_DISABLED=True)
        ui_utils.arm_db_cfg()
        yield app, db
        db.session.rollback()
        db.session.remove()


def make_job(db, **values):
    from arm.models.job import Job

    job = Job.__mapper__.class_manager.new_instance()
    job.status, job.devpath, job.crc_id = "success", "/dev/sr-test", "crc-test"
    job.disctype, job.title, job.year, job.video_type = "dvd", "Some Movie", "1999", "movie"
    job.start_time, job.ejected = datetime.datetime.now(), False
    for name, value in values.items():
        setattr(job, name, value)
    db.session.add(job)
    db.session.commit()
    return job


class _TextInputs(HTMLParser):
    """Collects the attributes of each <input type="text"> by its name."""

    def __init__(self):
        super().__init__()
        self.inputs = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "text":
            self.inputs[attrs["name"]] = attrs


def text_inputs(app, path, **query):
    response = app.test_client().get(path, query_string=query)
    assert response.status_code == 200
    parser = _TextInputs()
    parser.feed(response.get_data(as_text=True))
    return parser.inputs


PAGES = ["/titlesearch", "/customTitle"]


@pytest.mark.parametrize("path", PAGES)
def test_title_and_year_are_placeholders_not_values(ui, path):
    app, db = ui
    job = make_job(db, title="Alien", year="1979")
    inputs = text_inputs(app, path, job_id=job.job_id)

    assert inputs["title"].get("placeholder") == "Alien"
    assert inputs["year"].get("placeholder") == "1979"
    assert "value" not in inputs["title"]
    assert "value" not in inputs["year"]


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("missing", ["", None])
def test_placeholders_fall_back_when_the_job_has_no_title_or_year(ui, path, missing):
    app, db = ui
    job = make_job(db, title=missing, year=missing)
    inputs = text_inputs(app, path, job_id=job.job_id)

    assert inputs["title"]["placeholder"] == "Title..."
    assert inputs["year"]["placeholder"] == "Year..."
    assert "value" not in inputs["title"]
    assert "value" not in inputs["year"]


@pytest.mark.parametrize("path", PAGES)
def test_placeholder_is_escaped(ui, path):
    app, db = ui
    payload = '"><script>alert(1)</script>'
    job = make_job(db, title=payload)
    page = app.test_client().get(path, query_string={"job_id": job.job_id}).get_data(as_text=True)

    assert payload not in page
    assert text_inputs(app, path, job_id=job.job_id)["title"]["placeholder"] == payload


def test_title_search_is_not_flagged_invalid_before_it_is_submitted(ui):
    app, db = ui
    job = make_job(db)
    page = app.test_client().get("/titlesearch", query_string={"job_id": job.job_id}).get_data(as_text=True)

    assert "is-invalid" not in page


def test_submitting_a_blank_title_search_is_flagged_invalid(ui, monkeypatch):
    app, db = ui
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", False)
    job = make_job(db)
    query = {"title": "", "year": "", "save": "save", "job_id": job.job_id}
    response = app.test_client().get("/titlesearch", query_string=query)

    assert response.status_code == 200
    assert '$("[name=\'title\']").addClass("is-invalid")' in response.get_data(as_text=True)


def test_submitting_a_title_search_goes_to_the_results(ui, monkeypatch):
    app, db = ui
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", False)
    job = make_job(db)
    query = {"title": "Aliens", "year": "1986", "save": "save", "job_id": job.job_id}
    response = app.test_client().get("/titlesearch", query_string=query)

    assert response.status_code == 302
    assert "/list_titles?title=Aliens&year=1986" in response.headers["Location"]


def test_a_title_only_search_reaches_the_provider_and_shows_results(ui, monkeypatch):
    from arm.ui import utils as ui_utils

    app, db = ui
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", False)
    calls = []

    def fake_metadata_selector(func, query="", year="", imdb_id=""):
        calls.append((func, query, year))
        return {"Response": "True", "Search": [
            {"Title": "Alien", "Year": "1979", "imdbID": "tt0078748", "Type": "movie", "Poster": ""},
        ]}

    monkeypatch.setattr(ui_utils, "metadata_selector", fake_metadata_selector)
    job = make_job(db)
    query = {"title": "Alien", "year": "", "save": "save", "job_id": job.job_id}
    response = app.test_client().get("/titlesearch", query_string=query, follow_redirects=True)
    page = response.get_data(as_text=True)

    assert response.status_code == 200
    assert response.request.path == "/list_titles"
    assert calls == [("search", "Alien", "")]
    assert "Alien</strong> - Movie" in page
    assert "is-invalid" not in page


def test_search_results_page_keeps_the_users_query_filled_in(ui):
    app, db = ui
    job = make_job(db, title="Alien", year="1979")
    inputs = text_inputs(app, "/list_titles", title="Aliens", year="1986", job_id=job.job_id)

    assert inputs["title"]["value"] == "Aliens"
    assert inputs["year"]["value"] == "1986"
