import json
import pathlib

from tests.fixtures import sample
from transcript import (Transcript, episode_base, episode_id, is_clean_path, json_path_for,
                        render_markdown, render_srt, timestamp)

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def test_raw_markdown_matches_reference_output():
    assert render_markdown(sample.SEGMENTS, sample.META) == (FIXTURES / "raw.expected.md").read_text()


def test_srt_matches_reference_output():
    assert render_srt(sample.SEGMENTS) == (FIXTURES / "raw.expected.srt").read_text()


def test_clean_markdown_matches_reference_output():
    kept = [s for i, s in enumerate(sample.SEGMENTS) if i not in set(sample.AD_IDS)]
    got = render_markdown(
        kept, sample.META, heading_suffix=" — cleaned", show_duration=False,
        front_matter_extra=(("ai_cleaner", "opencode-go/deepseek-v4.1-flash-free"),
                            ("ad_intervals_removed", 2)),
        notes=("AI-cleaned derivative; the raw transcript is preserved alongside this file.",))
    assert got == (FIXTURES / "clean.expected.md").read_text()


def test_timestamps():
    assert timestamp(0) == "0:00"
    assert timestamp(59.9) == "0:59"
    assert timestamp(3700) == "1:01:40"
    assert "01:01:40,250 --> 01:02:03,400" in render_srt(sample.SEGMENTS)


def test_empty_transcript_renders_header_only():
    assert render_markdown([], {}).endswith("# Transcript\n\n")
    assert render_srt([]) == ""


def test_save_then_load_round_trips_and_writes_all_raw_files(tmp_path):
    saved = Transcript(tmp_path / "show" / "2026-01-01-ep.json", sample.META, sample.SEGMENTS)
    saved.save_raw()
    assert sorted(p.name for p in (tmp_path / "show").iterdir()) == [
        "2026-01-01-ep.json", "2026-01-01-ep.md", "2026-01-01-ep.srt"]
    assert json.loads(saved.json_path.read_text()) == {"meta": sample.META,
                                                       "segments": sample.SEGMENTS}
    loaded = Transcript.load(saved.json_path)
    assert (loaded.meta, loaded.segments) == (sample.META, sample.SEGMENTS)
    assert loaded.md_path.read_text() == (FIXTURES / "raw.expected.md").read_text()


def test_sibling_paths():
    t = Transcript("/out/show/2026-01-01-ep.v2.json")
    assert str(t.md_path) == "/out/show/2026-01-01-ep.v2.md"
    assert str(t.clean_path) == "/out/show/2026-01-01-ep.v2.clean.md"
    assert str(t.ads_path) == "/out/show/2026-01-01-ep.v2.ads.json"
    assert json_path_for(t.clean_path) == t.json_path
    assert json_path_for(t.md_path) == t.json_path
    assert is_clean_path(t.clean_path) and not is_clean_path(t.md_path)


def _existing(folder, name, source_file, sha, replaces=None):
    meta = {"source_file": source_file, "audio_sha256": sha}
    if replaces:
        meta["replaces_audio_sha256"] = replaces
    Transcript(folder / f"{name}.json", meta, [{"start": 0.0, "end": 1.0, "text": "hi"}]).save_raw()


def test_a_new_download_of_an_episode_takes_over_its_transcript_even_on_another_day(tmp_path):
    _existing(tmp_path, "2026-12-04-match", "a_c775_51408.mp3", "old")
    (tmp_path / "2026-12-04-match.ads.json").write_text("{}")
    base, replaces = episode_base(tmp_path / "2026-12-06-match", "a_6e8f_51408.mp3", "new")
    assert base == tmp_path / "2026-12-04-match" and replaces == ["old"]


def test_replaced_downloads_accumulate(tmp_path):
    _existing(tmp_path, "2026-12-04-match", "x_51408.mp3", "second", replaces=["first"])
    _, replaces = episode_base(tmp_path / "2026-12-04-match", "y_51408.mp3", "third")
    assert replaces == ["first", "second"]


def test_the_same_audio_again_keeps_its_place_and_what_it_replaced(tmp_path):
    _existing(tmp_path, "2026-12-04-match", "x_51408.mp3", "second", replaces=["first"])
    base, replaces = episode_base(tmp_path / "2026-12-04-match", "x_51408.mp3", "second")
    assert base == tmp_path / "2026-12-04-match" and replaces == ["first"]


def test_a_different_episode_with_the_same_title_and_day_gets_its_own_name(tmp_path):
    _existing(tmp_path, "2026-12-04-bonus", "bonus_111.mp3", "aaaa")
    base, replaces = episode_base(tmp_path / "2026-12-04-bonus", "bonus_222.mp3", "bbbbbbbbbbbb")
    assert base == tmp_path / "2026-12-04-bonus-bbbbbbbb" and replaces == []


def test_same_title_and_day_without_episode_ids_is_the_same_episode(tmp_path):
    _existing(tmp_path, "2026-12-04-ep", "ep.mp3", "old")
    assert episode_base(tmp_path / "2026-12-04-ep", "ep (1).mp3", "new") == (
        tmp_path / "2026-12-04-ep", ["old"])


def test_a_new_episode_uses_the_default_name_and_an_unreadable_one_is_not_overwritten(tmp_path):
    assert episode_base(tmp_path / "2026-12-04-ep", "ep_1.mp3", "s") == (tmp_path / "2026-12-04-ep", [])
    (tmp_path / "2026-12-04-ep.json").write_text("{not json")
    assert episode_base(tmp_path / "2026-12-04-ep", "ep_1.mp3", "s1234567890")[0] == \
        tmp_path / "2026-12-04-ep-s1234567"


def test_episode_id_is_the_number_podcast_addict_appends():
    assert episode_id("default_mp3_ywr_54578120_51408.mp3") == "51408"
    assert episode_id("THGU2678994750_51344.m4a") == "51344"
    assert episode_id("episode.mp3") is None and episode_id("") is None
