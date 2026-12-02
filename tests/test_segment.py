from songcut.segment import (
    SegmentParams,
    candidates,
    chunk_windows,
    clip_labels,
    filter_min,
    merge_intervals,
    pad_intervals,
)


def m(mm, ss=0.0):
    return mm * 60 + ss


def test_example_from_readme():
    # 10:00-11:20 and 11:30-12:40 are 10 s apart -> one song, padded to 09:58.5-12:42
    labels = [
        ("speech", m(9), m(10)),
        ("music", m(10), m(11, 20)),
        ("speech", m(11, 20), m(11, 30)),
        ("music", m(11, 30), m(12, 40)),
        ("speech", m(12, 40), m(14)),
    ]
    assert candidates(labels, SegmentParams(), total=m(20)) == [(m(9, 58.5), m(12, 42))]
    # 20 s of talk keeps them apart
    labels[2] = ("speech", m(11, 20), m(11, 40))
    labels[3] = ("music", m(11, 40), m(12, 50))
    assert len(candidates(labels, SegmentParams(), total=m(20))) == 2


def test_merge_gap_boundary():
    assert merge_intervals([(0, 10), (14, 20)], 4.0) == [(0, 20)]
    assert merge_intervals([(0, 10), (14.5, 20)], 4.0) == [(0, 10), (14.5, 20)]
    assert merge_intervals([(14, 20), (0, 10)], 4.0) == [(0, 20)]


def test_filter_and_pad():
    assert filter_min([(0, 59.9), (100, 160)], 60) == [(100, 160)]
    assert pad_intervals([(1, 50), (100, 199)], 1.5, 2.0, total=200) == [(0, 52), (98.5, 200)]


def test_chunks_cover_everything_with_context():
    w = chunk_windows(700, 300, 10)
    assert [(a, b) for a, b, _, _ in w] == [(0, 300), (300, 600), (600, 700)]
    assert [(c, d) for _, _, c, d in w] == [(0, 310), (290, 610), (590, 700)]


def test_clip_labels_keeps_middle_only():
    labels = [("music", 290, 305), ("speech", 305, 615)]
    assert clip_labels(labels, 300, 600) == [("music", 300, 305), ("speech", 305, 600)]


def test_song_across_chunk_border_is_one_candidate():
    labels = clip_labels([("music", 250, 300)], 0, 300) + clip_labels([("music", 300, 400)], 300, 600)
    assert candidates(labels, SegmentParams(pad_before=0, pad_after=0), 1000) == [(250, 400)]


def test_song_groups_and_identity_split():
    from songcut.segment import song_groups, split_by_identity

    labels = [("music", 0, 100), ("speech", 100, 130), ("music", 130, 250), ("speech", 250, 400),
              ("music", 400, 470)]
    groups = song_groups(labels, SegmentParams(merge_gap=60))
    assert groups == [[(0, 100), (130, 250)], [(400, 470)]]
    # two different songs 30 s apart -> split at the gap
    assert split_by_identity(groups[0], ["A", "B"]) == [(0, 100, 0), (130, 250, 1)]
    # same song (or unknown) -> one piece
    assert split_by_identity(groups[0], ["A", "A"]) == [(0, 250, 0)]
    assert split_by_identity(groups[0], [None, "B"]) == [(0, 250, 1)]
    runs = [(0, 50), (60, 120), (130, 200), (210, 260)]
    assert split_by_identity(runs, ["A", None, "B", "B"]) == [(0, 120, 0), (130, 260, 2)]


def test_identity_split_with_candidate_sets():
    from songcut.segment import split_by_identity

    runs = [(0, 50), (60, 120), (130, 200)]
    # the first run's locales disagreed ({2, 1}); a later run heard 1 -> still one song
    assert split_by_identity(runs, [frozenset({"2", "1"}), None, frozenset({"1"})]) == [(0, 200, 0)]
    assert split_by_identity(runs, [frozenset({"2"}), None, frozenset({"1"})]) == [(0, 120, 0), (130, 200, 2)]
