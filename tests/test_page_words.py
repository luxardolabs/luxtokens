"""The pages say Claude Code's and the display's codes in words: who made a request, how a
permission was decided, how a compaction started; an unknown code still reads as words."""

from app.services.views.context_chart_view_service import trigger_label
from app.services.views.dashboard_view_service import source_label
from app.services.views.insights_view_service import decision_label


def test_a_request_s_source_names_main_or_the_subagent() -> None:
    assert source_label("repl_main_thread") == "main"
    assert source_label("agent:builtin:Explore") == "Explore"
    assert source_label("agent:custom") == "custom"
    assert source_label("generate_session_title") == "generate session title"


def test_a_permission_decision_says_who_decided() -> None:
    assert decision_label("accept:config") == "allowed by your settings"
    assert decision_label("reject:user_reject") == "refused by you"
    assert decision_label("accept:user_temporary") == "allowed by you, once"
    assert decision_label("accept:") == "allowed"
    assert decision_label("reject:new_source") == "refused new source"


def test_a_compaction_says_how_it_started() -> None:
    assert trigger_label("auto") == "automatic"
    assert trigger_label("manual") == "you asked"
    assert trigger_label("some_new_way") == "some new way"
