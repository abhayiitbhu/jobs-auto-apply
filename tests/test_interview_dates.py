from datetime import date

from jobs_auto_apply.answers.interview_dates import nearest_interview_date_answer, parse_dates

TODAY = date(2026, 12, 14)


def test_text_question_picks_nearest_future_date_including_today():
    field = {"kind": "text"}
    assert (
        nearest_interview_date_answer("Availability for the interview (11 & 14 Dec)?", field, TODAY)
        == "Available on 14 Dec 2026"
    )


def test_radio_options_pick_earliest_future_option():
    field = {"kind": "radio", "options": ["19-Dec-26", "18-Dec-26"]}
    label = "Are you available for face to face on 18-Dec or 19-Dec"
    assert nearest_interview_date_answer(label, field, TODAY) == "18-Dec-26"


def test_past_options_skipped():
    field = {"kind": "radio", "options": ["10 Dec", "16th December 2026"]}
    assert nearest_interview_date_answer("Interview slot?", field, TODAY) == "16th December 2026"


def test_all_dates_past_returns_none():
    assert nearest_interview_date_answer("Interview on 2 Dec?", {"kind": "text"}, TODAY) is None


def test_yes_no_question_left_alone():
    field = {"kind": "radio", "options": ["Yes", "No"]}
    assert nearest_interview_date_answer("Available for F2F interview on 20 Dec?", field, TODAY) is None


def test_non_interview_question_ignored():
    assert nearest_interview_date_answer("Joining date (20 Dec)?", {"kind": "text"}, TODAY) is None


def test_january_date_asked_in_december_rolls_to_next_year():
    assert parse_dates("interview on 5th Jan", TODAY) == [date(2027, 1, 5)]


def test_month_then_day():
    assert parse_dates("interview Dec 18, 2026", TODAY) == [date(2026, 12, 18)]
