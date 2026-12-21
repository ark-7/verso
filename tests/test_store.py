import pytest

from verso.models import OutlineEntry, WritingMode
from verso.store import AmbiguousStoryError, StoryError, StoryProject


def test_create_and_reload(tmp_path):
    root = tmp_path / "the-ferryman"
    StoryProject.create(root, title="The Ferryman", author="A. Author")

    assert (root / "story.json").is_file()
    assert (root / "chapters").is_dir()
    assert (root / "exports").is_dir()

    reloaded = StoryProject.load(root / "chapters")
    assert reloaded.meta.title == "The Ferryman"
    assert reloaded.meta.author == "A. Author"
    assert reloaded.root == root.resolve()


def test_story_preferences_roundtrip(tmp_path):
    root = tmp_path / "story"
    project = StoryProject.create(root, title="The Ferryman")
    project.meta.opening = "A storm."
    project.meta.ending = "She pays with her name."
    project.meta.references = ["The Odyssey"]
    project.meta.notes = "Keep the river ambiguous."
    project.meta.target_chapters = 8
    project.meta.export_format = "pdf"
    project.meta.outline = [
        OutlineEntry(title="The Storm", direction="The ferry capsizes.")
    ]
    project.save_meta()

    reloaded = StoryProject.load(root)

    assert reloaded.meta.opening == "A storm."
    assert reloaded.meta.ending == "She pays with her name."
    assert reloaded.meta.references == ["The Odyssey"]
    assert reloaded.meta.notes == "Keep the river ambiguous."
    assert reloaded.meta.target_chapters == 8
    assert reloaded.meta.export_format == "pdf"
    assert reloaded.meta.outline[0].direction == "The ferry capsizes."


def test_chapter_roundtrip(tmp_path):
    project = StoryProject.create(tmp_path / "story", title="T")
    project.add_chapter(1, "The Storm", "Mara rowed.\n\nShe waited.")

    chapter = project.chapter(1)
    assert chapter.title == "Chapter 1: The Storm"
    assert chapter.body == "Mara rowed.\n\nShe waited."
    assert chapter.words == 4
    assert chapter.path.name == "001-the-storm.md"


def test_screenplay_chapters_are_stored_as_fountain(tmp_path):
    project = StoryProject.create(
        tmp_path / "script", title="The Ferryman", mode="screenplay"
    )
    project.add_chapter(1, "Cold Open", "INT. FERRY - NIGHT\n\nMARA\nI owe nothing.")

    assert project.meta.mode.value == "screenplay"
    assert project.meta.export_format == "fountain"
    assert project.chapter_suffix == ".fountain"
    assert project.is_screenplay is True
    assert project.chapter(1).path.name == "001-cold-open.fountain"


def test_chapter_reader_sees_both_markdown_and_fountain(tmp_path):
    project = StoryProject.create(tmp_path / "story", title="T")
    project.add_chapter(1, "One", "Markdown prose.")
    project.meta.mode = "screenplay"
    project.add_chapter(2, "Two", "INT. ROOM - DAY\n\nAction.")

    assert [chapter.path.suffix for chapter in project.chapters()] == [
        ".md",
        ".fountain",
    ]


def test_next_chapter_number_handles_gaps(tmp_path):
    project = StoryProject.create(tmp_path / "story", title="T")
    project.add_chapter(1, "One", "a")
    project.add_chapter(3, "Three", "c")

    assert project.next_chapter_number() == 4
    assert [chapter.number for chapter in project.chapters()] == [1, 3]
    assert project.chapter(3).number == 3
    with pytest.raises(StoryError, match="does not exist"):
        project.chapter(2)


def test_duplicate_chapter_numbers_prefer_the_current_mode(tmp_path):
    project = StoryProject.create(tmp_path / "story", title="T")
    project.add_chapter(1, "One", "Markdown prose.")
    project.meta.mode = WritingMode.screenplay
    project.save_meta()
    project.add_chapter(1, "One", "INT. ROOM - DAY\n\nAction.")

    chapters = project.chapters()

    assert [chapter.path.suffix for chapter in chapters] == [".fountain"]
    assert project.chapter(1).body.startswith("INT. ROOM")


def test_partial_helpers_track_and_archive_partials(tmp_path):
    project = StoryProject.create(tmp_path / "story", title="T")
    part = project.chapters_dir / "001-the-storm.md.part"
    part.write_text("# Chapter 1: The Storm\n\nMara rowed.\n", encoding="utf-8")

    assert project.partial_for(1) == part
    assert project.partial_words(1) == 2

    archived = project.archive_partial(part)

    assert not part.exists()
    assert archived.parent == project.drafts_dir
    assert archived.name.startswith("001-the-storm-")
    assert archived.suffix == ".md"
    assert "Mara rowed." in archived.read_text(encoding="utf-8")
    assert project.partial_for(1) is None
    assert project.draft_files() == [archived]


def test_archiving_a_second_partial_never_overwrites_the_first(tmp_path):
    project = StoryProject.create(tmp_path / "story", title="T")
    part = project.chapters_dir / "001-one.md.part"
    part.write_text("first attempt", encoding="utf-8")
    first = project.archive_partial(part)
    part.write_text("second attempt", encoding="utf-8")
    second = project.archive_partial(part)

    assert first != second
    assert "first attempt" in first.read_text(encoding="utf-8")
    assert "second attempt" in second.read_text(encoding="utf-8")
    assert len(project.draft_files()) == 2


def test_discover_finds_stories_up_to_two_levels(tmp_path):
    StoryProject.create(tmp_path / "one", title="One")
    StoryProject.create(tmp_path / "group" / "two", title="Two")

    found = StoryProject.discover(tmp_path)

    assert [project.meta.title for project in found] == ["One", "Two"]


def test_discover_skips_hidden_and_build_dirs(tmp_path):
    StoryProject.create(tmp_path / ".hidden", title="Hidden")
    StoryProject.create(tmp_path / "__pycache__", title="Cache")

    assert StoryProject.discover(tmp_path) == []


def test_discover_does_not_descend_into_a_story(tmp_path):
    StoryProject.create(tmp_path / "outer", title="Outer")
    StoryProject.create(tmp_path / "outer" / "nested" / "inner", title="Inner")

    found = StoryProject.discover(tmp_path)

    assert [project.meta.title for project in found] == ["Outer"]


def test_discover_respects_depth(tmp_path):
    StoryProject.create(tmp_path / "a" / "b" / "deep", title="Deep")

    assert StoryProject.discover(tmp_path) == []
    assert [project.meta.title for project in StoryProject.discover(tmp_path, depth=3)] == [
        "Deep"
    ]


def test_resolve_auto_selects_single_nearby_story(tmp_path):
    StoryProject.create(tmp_path / "stories" / "one", title="One")

    assert StoryProject.resolve(tmp_path).meta.title == "One"


def test_resolve_prefers_a_story_in_the_current_tree(tmp_path):
    outer = StoryProject.create(tmp_path / "outer", title="Outer")

    assert StoryProject.resolve(outer.root / "chapters").meta.title == "Outer"


def test_resolve_reports_ambiguous_stories(tmp_path):
    StoryProject.create(tmp_path / "a", title="A")
    StoryProject.create(tmp_path / "b", title="B")

    with pytest.raises(AmbiguousStoryError) as excinfo:
        StoryProject.resolve(tmp_path)

    assert {path.name for path in excinfo.value.candidates} == {"a", "b"}
    assert "Multiple stories found nearby" in str(excinfo.value)


def test_resolve_without_any_story(tmp_path):
    with pytest.raises(StoryError, match="No story found"):
        StoryProject.resolve(tmp_path)
