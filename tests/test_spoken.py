"""What of a voice reply he hears (core/spoken.py): the opener and the last block only, two sentences
each -- never the narration between tool calls (Jack, 2026-10-27, a hard requirement)."""
from assistant.core.spoken import SpokenReply, cap


def test_narration_between_tool_calls_is_never_spoken():
    said = []
    s = SpokenReply(said.append)
    s("One moment, sir.")
    s.tool_started()
    s("Let me check the layout. Good, that's a 2x3 grid.")
    s.tool_started()
    s("Done, sir.")
    assert s.finish() == "One moment, sir. Done, sir."
    assert "layout" not in "".join(said)


def test_each_part_stops_at_two_sentences():
    said = []
    s = SpokenReply(said.append)
    s("It's 72.5 degrees, sir. ")
    s("Sunny. Wind is low.")
    assert s.finish() == "It's 72.5 degrees, sir. Sunny."
    assert cap("A b. C d? E f! G.") == "A b. C d?"


def test_a_staged_action_is_read_back_whole():
    s = SpokenReply(lambda _: None)
    s.tool_started()
    s("Text to Sam: running late. Send it? Say yes or no.")
    assert s.finish(whole=True).endswith("Say yes or no.")


def test_cancelled_turn_keeps_only_what_was_heard():
    s = SpokenReply(lambda _: None)
    s("On it, sir.")
    s.tool_started()
    s("Narration nobody heard.")
    assert s.text == "On it, sir."


def test_web_search_sources_are_never_read_out():
    s = SpokenReply(lambda _: None)
    s.tool_started()
    s("You've got 26 reminders, sir.\n\nSources:\n- [Time in Tokyo](https://time.is/Tokyo)")
    assert s.finish() == "You've got 26 reminders, sir."
    assert cap("It's 8 am in Tokyo.\n\nSources:\n- [a](https://b.c)") == "It's 8 am in Tokyo."
    assert cap("Line one\nLine two\nLine three") == "Line one Line two"


def test_lines_are_spoken_as_separate_sentences():
    s = SpokenReply(lambda _: None)
    s("Line one\nLine two\nLine three")
    assert s.finish() == "Line one Line two"
