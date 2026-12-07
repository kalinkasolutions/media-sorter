import io
import json
import re
import signal
import urllib.error

import pytest

import media_sorter as sorter

# taken before the autouse fixture swaps it for the fake catalogue
REAL_TMDB_SEARCH = sorter.tmdb_search
REAL_TMDB_SEASON_EPISODES = sorter.tmdb_season_episodes
REAL_IGDB_SEARCH = sorter.igdb_search

# As strict as TMDb's search API: every query word must be in the title, and the year must match
# the first release or, for movies, any later one.
CATALOGUE = {
    "movie": [
        {"title": "Tornado", "release_date": "2025-06-06", "id": 100},
        {"title": "Zum Glück gibt's Schreiner", "release_date": "2020-02-01", "id": 101},
        {"title": "Dune: Part Two", "release_date": "2024-02-27", "id": 102},
        {"title": "Dune", "release_date": "2021-09-15", "id": 103},
        {"title": "Schreiner", "release_date": "2011-01-01", "id": 104},
        {"title": "2001: A Space Odyssey", "release_date": "1968-04-02", "id": 105},
        {"title": "13 Hours: The Secret Soldiers of Benghazi", "release_date": "2016-01-13", "id": 106},
        {"title": "28 Years Later: The Bone Temple", "release_date": "2026-01-14", "id": 107},
        {"title": "The Eagle Huntress", "release_date": "2016-11-02", "later_release_years": ["2026"], "id": 111},
        {"title": "The Huntress", "release_date": "2026-01-22", "id": 112},
    ],
    "tv": [
        {"name": "Elsbeth", "first_air_date": "2024-02-29", "id": 108},
        {"name": "The Bear", "first_air_date": "2022-06-23", "id": 109},
        {"name": "Lupin", "first_air_date": "2021-01-08", "id": 110},
        {"name": "Scrubs", "first_air_date": "2001-10-02", "id": 4556},
        {"name": "Scrubs", "first_air_date": "2026-02-25", "id": 295778},
        {"name": "Modern Family", "first_air_date": "2009-09-23", "id": 1421},
    ],
}

EPISODES = {
    (1421, 1): [
        {"episode_number": 1, "name": "Pilot"},
        {"episode_number": 2, "name": "The Bicycle Thief"},
        {"episode_number": 3, "name": "Come Fly with Me"},
        {"episode_number": 4, "name": "The Incident: Part 1?"},
        {"episode_number": 5, "name": ""},
    ],
}


# IGDB's answers as seen for these names; its search puts other games first at times
GAMES = {
    "Baba Is You": [
        {"name": "Baba Is You: Baba Make Level", "first_release_date": 1609459200, "game_type": 14},
        {"name": "Baba is You Xtreme", "first_release_date": 1641024000, "game_type": 0},
        {"name": "Baba Is You", "first_release_date": 1552521600, "game_type": 0},
    ],
    "Grand Theft Auto IV": [
        {"name": "Grand Theft Auto IV", "first_release_date": 1209427200, "game_type": 0},
        {"name": "Grand Theft Auto IV: The Lost and Damned", "first_release_date": 1234224000, "game_type": 2},
    ],
    "Graveyard Keeper 2": [{"name": "Graveyard Keeper II", "first_release_date": 1767225600, "game_type": 0}],
    "Hollow Knight": [
        {"name": "Hollow Knight", "first_release_date": 1699833600, "game_type": 5},
        {"name": "Hollow Knight", "first_release_date": 1487894400, "game_type": 0},
    ],
    "Phantom Blade Zero": [{"name": "Phantom Blade Zero", "first_release_date": 1757116800, "game_type": 0}],
    "Undertale": [{"name": "Undertale", "first_release_date": 1442534400, "game_type": 0}],
    "Graveyard": [{"name": "Graveyard Shift", "first_release_date": 946684800, "game_type": 0}],
}


def words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def fake_tmdb_search(kind: str, params: dict) -> list[dict]:
    date_field = "release_date" if kind == "movie" else "first_air_date"
    title_field = "title" if kind == "movie" else "name"
    year = params.get("year") or params.get("first_air_date_year")
    return [
        entry for entry in CATALOGUE[kind]
        if words(params["query"]) <= words(entry[title_field])
        and (not year or str(year) in [entry[date_field][:4], *entry.get("later_release_years", [])])
    ]


class StopWatching(Exception):
    pass


@pytest.fixture(autouse=True)
def library(tmp_path, monkeypatch):
    for folder in ("downloads", "movies", "series", "games"):
        (tmp_path / folder).mkdir()
    monkeypatch.setattr(sorter, "DOWNLOADS", tmp_path / "downloads")
    monkeypatch.setattr(sorter, "MOVIES", tmp_path / "movies")
    monkeypatch.setattr(sorter, "SERIES", tmp_path / "series")
    monkeypatch.setattr(sorter, "GAMES", tmp_path / "games")
    monkeypatch.setattr(sorter, "DRY_RUN", False)
    monkeypatch.setattr(sorter, "PLEX_URL", "")
    for host_path in ("HOST_DOWNLOADS", "HOST_MOVIES", "HOST_SERIES", "HOST_GAMES"):
        monkeypatch.setattr(sorter, host_path, "")
    monkeypatch.setattr(sorter, "run_now", False)
    monkeypatch.setattr(sorter, "tmdb_search", fake_tmdb_search)
    monkeypatch.setattr(sorter, "tmdb_season_episodes", lambda show_id, season: EPISODES.get((show_id, season), []))
    monkeypatch.setattr(sorter, "igdb_search", lambda query: GAMES.get(query, []))
    # one byte per second keeps the length check apart from ffprobe
    monkeypatch.setattr(sorter, "video_seconds", lambda path: path.stat().st_size)
    sorter.tmdb_lookup.cache_clear()
    sorter.episode_titles.cache_clear()
    sorter.igdb_lookup.cache_clear()
    sorter.igdb_token.cache_clear()
    return tmp_path


def download(relative_path: str, size: int = 1000):
    path = sorter.DOWNLOADS / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def library_files(library) -> list[str]:
    return sorted(
        str(path.relative_to(library)) for path in library.rglob("*")
        if path.is_file() and not path.is_relative_to(library / "downloads")
    )


def run_rounds(monkeypatch, rounds: int, before_round=None) -> list[set[str]]:
    """Runs watch() for a number of polls and returns the Plex rescans it asked for."""
    rescans = []
    monkeypatch.setattr(sorter, "refresh_plex", lambda plex_types: plex_types and rescans.append(plex_types))
    finished = 0

    def next_poll():
        nonlocal finished
        finished += 1
        if finished == rounds:
            raise StopWatching
        if before_round:
            before_round(finished + 1)

    monkeypatch.setattr(sorter, "sleep_until_next_poll", next_poll)
    with pytest.raises(StopWatching):
        sorter.watch()
    return rescans


# Naming


@pytest.mark.parametrize("name, expected", [
    ("Mission: Impossible (1996)", "Mission Impossible (1996)"),
    ("2:22 (2017)", "2 22 (2017)"),
    ("13 Hours: The Secret Soldiers of Benghazi (2016)", "13 Hours The Secret Soldiers of Benghazi (2016)"),
    ('What? A "Movie" (2020)', "What A Movie (2020)"),
    ("AC/DC Live (1991)", "ACDC Live (1991)"),
    ("Trailing dot.", "Trailing dot"),
])
def test_safe_filename_follows_the_library_and_drops_characters_windows_trips_over(name, expected):
    assert sorter.safe_filename(name) == expected


def test_episode_code():
    assert sorter.episode_code(3, [2]) == "s03.e02"
    assert sorter.episode_code(1, [1, 2]) == "s01.e01-e02"


MODERN_FAMILY = sorter.TmdbMatch("Modern Family (2009)", 1421)


@pytest.mark.parametrize("episode, expected", [
    (1, "Modern.Family.s01.e01.Pilot.1080p.HEVC"),
    ([2, 3], "Modern.Family.s01.e02-e03.The.Bicycle.Thief+Come.Fly.with.Me.1080p.HEVC"),
    (4, "Modern.Family.s01.e04.The.Incident.Part.1.1080p.HEVC"),
    (5, "Modern.Family.s01.e05.1080p.HEVC"),
    (99, "Modern.Family.s01.e99.1080p.HEVC"),
])
def test_episode_file_name_carries_the_tmdb_title_and_quality(episode, expected):
    guess = {"season": 1, "episode": episode, "screen_size": "1080p", "video_codec": "H.265"}
    assert sorter.episode_file_name(MODERN_FAMILY, guess) == expected


def test_episode_file_name_without_tmdb_season_or_quality_has_just_show_and_code():
    assert sorter.episode_file_name(MODERN_FAMILY, {"season": 7, "episode": 1}) == "Modern.Family.s07.e01"


def test_episode_file_name_from_a_real_release():
    guess = sorter.guessit("Modern.Family.S01.German.DL.1080p.WEB.x265-OHD/modern.family.s01e02.mkv")
    assert sorter.episode_file_name(MODERN_FAMILY, guess) == "Modern.Family.s01.e02.The.Bicycle.Thief.1080p.HEVC"


@pytest.mark.parametrize("video_codec, label", [("H.265", "HEVC"), ("H.264", "H264"), ("AV1", "AV1"), (None, None)])
def test_codec_label(video_codec, label):
    assert sorter.codec_label(video_codec) == label


def test_with_umlauts():
    assert sorter.with_umlauts("Zum Glueck gibts Schreiner") == "Zum Glück gibts Schreiner"
    assert sorter.with_umlauts("Aerger mit Oele") == "Ärger mit Öle"


@pytest.mark.parametrize("path, expected", [
    ("Movie.2020/sample.mkv", True),
    ("Movie.2020/Sample/movie-sample.mkv", True),
    ("Movie.2020/movie.mkv", False),
    ("Samples.Of.Life.2020/movie.mkv", False),
])
def test_is_sample(path, expected):
    assert sorter.is_sample(sorter.Path(path)) == expected


@pytest.mark.parametrize("a, b", [
    ("2 22 (2017)", "2:22 (2017)"),
    ("28 Years Later: The Bone Temple (2026)", "28 Years Later The Bone Temple (2026)"),
    ("Zum Glück gibts Schreiner (2020)", "Zum Glück gibt's Schreiner (2020)"),
    ("Spiderman (2002)", "Spider-Man (2002)"),
    ("the bear (2022)", "The Bear (2022)"),
])
def test_folder_key_ignores_spelling(a, b):
    assert sorter.folder_key(a) == sorter.folder_key(b)


def test_folder_key_keeps_the_year_apart():
    assert sorter.folder_key("Dune (1984)") != sorter.folder_key("Dune (2021)")


# TMDb search


def test_search_attempts_go_from_exact_to_loose_and_loose_ones_need_the_year():
    assert sorter.search_attempts("Zum Glueck gibts Schreiner", 2020) == [
        ("Zum Glueck gibts Schreiner", 2020),
        ("Zum Glück gibts Schreiner", 2020),
        ("Glück gibts Schreiner", 2020),
        ("Zum gibts Schreiner", 2020),
        ("Zum Glück Schreiner", 2020),
        ("Zum Glück gibts", 2020),
        ("Zum Glueck gibts Schreiner", None),
        ("Zum Glück gibts Schreiner", None),
    ]


def test_search_attempts_drop_a_series_number_from_a_two_word_title():
    assert sorter.search_attempts("Pusher 1", 1996) == [("Pusher 1", 1996), ("Pusher", 1996), ("Pusher 1", None)]
    assert sorter.search_attempts("The Bear", 2022) == [("The Bear", 2022), ("The Bear", None)]


def test_search_attempts_without_a_year_never_leave_words_out():
    assert sorter.search_attempts("The Bear", None) == [("The Bear", None)]


def test_tmdb_lookup_finds_a_german_title_written_without_umlauts_and_apostrophe():
    assert sorter.tmdb_lookup("movie", "Zum Glueck gibts Schreiner", 2020).name == "Zum Glück gibt's Schreiner (2020)"


def test_tmdb_lookup_does_not_guess_a_different_movie_by_leaving_words_out():
    assert sorter.tmdb_lookup("movie", "Zum Glueck gibts Schreiner", 1999) is None


def test_tmdb_lookup_falls_back_to_no_year_when_the_year_is_off():
    assert sorter.tmdb_lookup("movie", "Tornado", 2024).name == "Tornado (2025)"


def test_tmdb_lookup_skips_an_old_movie_that_matches_the_year_only_by_a_later_screening():
    assert sorter.tmdb_lookup("movie", "The Huntress", 2026).name == "The Huntress (2026)"


def test_tmdb_lookup_makes_the_name_safe_for_a_folder():
    assert sorter.tmdb_lookup("movie", "Dune Part Two", 2024).name == "Dune Part Two (2024)"


def test_tmdb_lookup_for_series():
    assert sorter.tmdb_lookup("tv", "Elsbeth", None).name == "Elsbeth (2024)"


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def sent_requests(monkeypatch):
    """Lets the real TMDb calls run against a fake TMDb and collects what it sends."""
    monkeypatch.setattr(sorter, "tmdb_search", REAL_TMDB_SEARCH)
    monkeypatch.setattr(sorter, "tmdb_season_episodes", REAL_TMDB_SEASON_EPISODES)
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return FakeResponse(json.dumps({"results": [], "episodes": []}).encode())

    monkeypatch.setattr(sorter.urllib.request, "urlopen", fake_urlopen)
    return requests


def test_tmdb_season_episodes_asks_for_the_season(monkeypatch, sent_requests):
    sorter.tmdb_season_episodes(1421, 1)

    assert "/3/tv/1421/season/1?" in sent_requests[0].full_url


def test_tmdb_season_episodes_of_a_season_tmdb_does_not_know_is_empty(monkeypatch):
    def not_found(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(sorter.urllib.request, "urlopen", not_found)
    assert REAL_TMDB_SEASON_EPISODES(1421, 42) == []


def test_tmdb_search_sends_a_read_access_token_as_bearer(monkeypatch, sent_requests):
    monkeypatch.setattr(sorter, "TMDB_KEY", ' "eyJhbGciOiJIUzI1NiJ9.token" ')
    sorter.tmdb_search("movie", {"query": "Tornado"})

    assert sent_requests[0].get_header("Authorization") == "Bearer eyJhbGciOiJIUzI1NiJ9.token"
    assert "api_key" not in sent_requests[0].full_url


def test_tmdb_search_sends_a_v3_key_as_parameter(monkeypatch, sent_requests):
    monkeypatch.setattr(sorter, "TMDB_KEY", "0123456789abcdef")
    sorter.tmdb_search("movie", {"query": "Tornado"})

    assert "api_key=0123456789abcdef" in sent_requests[0].full_url
    assert sent_requests[0].get_header("Authorization") is None


def test_tmdb_search_stops_on_a_rejected_key(monkeypatch, sent_requests):
    def unauthorised(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(sorter.urllib.request, "urlopen", unauthorised)
    with pytest.raises(SystemExit, match="TMDb rejected TMDB_KEY"):
        sorter.tmdb_search("movie", {"query": "Tornado"})


# Planning


def test_plan_movie_names_the_folder_and_keeps_the_file_name(library):
    item = sorter.DOWNLOADS / "Tornado 2025 GERMAN DL 1080p WEB H264-MGE - by Someone"
    video = download(f"{item.name}/tornado.2025.german.dl.1080p.web.h264-mge.mkv", size=5000)
    download(f"{item.name}/tornado.2025.sample.mkv", size=9000)
    download(f"{item.name}/info.txt")

    assert sorter.plan(item) == [
        sorter.Placement(video, sorter.MOVIES / "Tornado (2025)" / video.name, "movie"),
    ]


def test_plan_movie_with_a_part_in_its_title(library):
    item = sorter.DOWNLOADS / "Dune.Part.Two.2024.1080p.WEB-DL.x265-GRP"
    video = download(f"{item.name}/movie.mkv")

    assert sorter.plan(item)[0].destination == sorter.MOVIES / "Dune Part Two (2024)" / "movie.mkv"


def test_plan_episode_named_like_the_library_gets_its_title(library):
    video = download("Modern Family (2009) - S01E01.mkv")

    assert sorter.plan(video)[0].destination == (
        sorter.SERIES / "Modern Family (2009)" / "season_01" / "Modern.Family.s01.e01.Pilot.mkv"
    )


def test_plan_season_pack_puts_every_episode_into_its_season_folder(library):
    item = sorter.DOWNLOADS / "Elsbeth S03 German DL WEB x264-4SF - serienfans org"
    for episode in ("02", "20"):
        download(f"{item.name}/4sf-elsbeth-sd-s03e{episode}.mkv")

    destinations = sorted(placement.destination for placement in sorter.plan(item))
    season = sorter.SERIES / "Elsbeth (2024)" / "season_03"
    assert destinations == [season / "Elsbeth.s03.e02.H264.mkv", season / "Elsbeth.s03.e20.H264.mkv"]


def test_plan_episode_takes_the_season_from_the_folder_when_the_file_lacks_it(library):
    item = sorter.DOWNLOADS / "The.Bear.S02E05.1080p.WEB.h264-GRP"
    download(f"{item.name}/abc123.mkv")

    assert sorter.plan(item)[0].destination == sorter.SERIES / "The Bear (2022)" / "season_02" / "The.Bear.s02.e05.1080p.H264.mkv"


TVS_SEASON = "Modern.Family.S01.German.DD51.Dubbed.DL.1080p.AmazonHD.x264-TVS - serienfans.org"


def test_plan_episode_numbered_only_by_season_and_episode_digits(library):
    item = sorter.DOWNLOADS / TVS_SEASON
    download(f"{item.name}/tvs-mf-dd51-ded-dl-18p-azhd-x264-102.mkv")

    assert sorter.plan(item)[0].destination == (
        sorter.SERIES / "Modern Family (2009)" / "season_01" / "Modern.Family.s01.e02.The.Bicycle.Thief.1080p.H264.mkv"
    )


def test_plan_episode_takes_the_codec_from_the_file_rather_than_the_release_folder(library):
    item = sorter.DOWNLOADS / TVS_SEASON
    download(f"{item.name}/Modern.Family.s01.e02.The.Bicycle.Thief.720p.HEVC.mkv")

    assert sorter.plan(item)[0].destination == (
        sorter.SERIES / "Modern Family (2009)" / "season_01" / "Modern.Family.s01.e02.The.Bicycle.Thief.720p.HEVC.mkv"
    )


@pytest.mark.parametrize("stem, season, episode", [
    ("tvs-mf-dd51-ded-dl-18p-azhd-x264-601", 6, 1),
    ("tvs-mf-dd51-ded-dl-18p-azhd-avc-1022", 10, 22),
    ("tvs-mf-avc-1001 1080p HEVC", 10, 1),
    ("tvs-mf-dd51-x264-1080p", 10, None),
    ("tvs-mf-dd51-ded-dl-18p-azhd-x264-601", 5, None),
])
def test_episode_number_in_season(stem, season, episode):
    assert sorter.episode_number_in_season(stem, season) == episode


def test_plan_leaves_a_folder_without_video_or_game(library):
    item = sorter.DOWNLOADS / "Well Dweller-ElAmigos"
    download(f"{item.name}/game.part01.rar")
    download(f"{item.name}/info.txt")

    with pytest.raises(sorter.NotRecognised, match="no video or game file"):
        sorter.plan(item)


def test_plan_leaves_a_movie_tmdb_does_not_know(library):
    item = sorter.DOWNLOADS / "Totally.Unknown.Film.2023.1080p"
    download(f"{item.name}/movie.mkv")

    with pytest.raises(sorter.NotRecognised, match="TMDb has no movie"):
        sorter.plan(item)


@pytest.mark.parametrize("existing, release", [
    ("2001 A Space Odyssey (1968)", "2001.A.Space.Odyssey.1968.1080p.BluRay"),
    ("13 Hours The Secret Soldiers of Benghazi (2016)", "13.Hours.The.Secret.Soldiers.of.Benghazi.2016.1080p.BluRay"),
    ("28 Years Later: The Bone Temple (2026)", "28.Years.Later.The.Bone.Temple.2026.1080p.WEB"),
])
def test_plan_movie_reuses_the_existing_folder_even_when_spelled_differently(library, existing, release):
    (sorter.MOVIES / existing).mkdir()
    item = sorter.DOWNLOADS / release
    download(f"{release}/movie.mkv")

    assert sorter.plan(item)[0].destination == sorter.MOVIES / existing / "movie.mkv"


def test_plan_movie_does_not_reuse_a_folder_of_another_year(library):
    (sorter.MOVIES / "Dune (1984)").mkdir()
    item = sorter.DOWNLOADS / "Dune.2021.1080p.WEB"
    download(f"{item.name}/movie.mkv")

    assert sorter.plan(item)[0].destination == sorter.MOVIES / "Dune (2021)" / "movie.mkv"


def test_plan_episode_puts_a_new_season_into_the_existing_show_folder(library):
    (sorter.SERIES / "the bear (2022)" / "season_01").mkdir(parents=True)
    item = sorter.DOWNLOADS / "The.Bear.S02E01.1080p.WEB"
    download(f"{item.name}/the.bear.s02e01.mkv")

    assert sorter.plan(item)[0].destination == (
        sorter.SERIES / "the bear (2022)" / "season_02" / "The.Bear.s02.e01.1080p.mkv"
    )


@pytest.mark.parametrize("existing", ["season_04", "Season 04", "Season 4"])
def test_plan_episode_reuses_the_season_folder_however_it_is_spelled(library, existing):
    (sorter.SERIES / "Lupin" / existing).mkdir(parents=True)
    item = sorter.DOWNLOADS / "Lupin.S04E03.GERMAN.DL.1080P.WEB.X264-WAYNE"
    download(f"{item.name}/lupin.s04e03.german.dl.1080p.web.x264-wayne.mkv")

    assert sorter.plan(item)[0].destination.parent == sorter.SERIES / "Lupin" / existing


def test_plan_episode_reuses_a_show_folder_without_the_year(library):
    (sorter.SERIES / "Lupin" / "season_03").mkdir(parents=True)
    item = sorter.DOWNLOADS / "Lupin.S04E03.GERMAN.DL.1080P.WEB.X264-WAYNE"
    download(f"{item.name}/lupin.s04e03.german.dl.1080p.web.x264-wayne.mkv")

    assert sorter.plan(item)[0].destination == sorter.SERIES / "Lupin" / "season_04" / "Lupin.s04.e03.1080p.H264.mkv"


def test_plan_episode_does_not_reuse_a_folder_without_the_year_that_tmdb_takes_for_another_show(library):
    (sorter.SERIES / "Scrubs" / "season_01").mkdir(parents=True)
    item = sorter.DOWNLOADS / "Scrubs.2026.S01E01.GERMAN.DL.1080p.WEB.x264"
    download(f"{item.name}/scrubs.2026.s01e01.mkv")

    assert sorter.plan(item)[0].destination.parent.parent == sorter.SERIES / "Scrubs (2026)"


@pytest.mark.parametrize("release, folder", [
    ("Scrubs.2001.S09E01.1080p.WEB", "Scrubs (2001) {tmdb-4556}"),
    ("Scrubs.2026.S01E02.1080p.WEB", "Scrubs (2026) {tmdb-295778}"),
])
def test_plan_episode_puts_a_show_into_the_folder_tagged_with_its_tmdb_id(library, release, folder):
    (sorter.SERIES / "Scrubs (2001) {tmdb-4556}").mkdir()
    (sorter.SERIES / "Scrubs (2026) {tmdb-295778}").mkdir()
    item = sorter.DOWNLOADS / release
    download(f"{release}/episode.mkv")

    assert sorter.plan(item)[0].destination.parent.parent == sorter.SERIES / folder


def test_plan_episode_prefers_the_show_folder_with_the_year(library):
    (sorter.SERIES / "Lupin").mkdir()
    (sorter.SERIES / "Lupin (2021)").mkdir()
    item = sorter.DOWNLOADS / "Lupin.S04E03.GERMAN.DL.1080P.WEB.X264-WAYNE"
    download(f"{item.name}/lupin.s04e03.german.dl.1080p.web.x264-wayne.mkv")

    assert sorter.plan(item)[0].destination.parent.parent == sorter.SERIES / "Lupin (2021)"


# Moving


def test_file_into_library_moves_the_video_and_deletes_the_download(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    video = download(f"{item.name}/tornado.mkv", size=4321)
    download(f"{item.name}/link.url")
    download(f"{item.name}/site.html")

    sorter.file_into_library(item, sorter.plan(item))

    moved = sorter.MOVIES / "Tornado (2025)" / "tornado.mkv"
    assert moved.stat().st_size == 4321
    assert not item.exists()
    assert not video.exists()


def test_file_into_library_in_a_dry_run_moves_nothing(library, monkeypatch):
    monkeypatch.setattr(sorter, "DRY_RUN", True)
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")

    sorter.file_into_library(item, sorter.plan(item))

    assert item.exists()
    assert library_files(library) == []


def library_file(relative_path: str, content: bytes = b"older version"):
    path = sorter.MOVIES.parent / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_another_release_of_a_movie_is_marked_as_duplicate_and_not_copied(library, host_paths):
    library_file("movies/Tornado (2025)/tornado.2025.720p.web.mkv")
    item = sorter.DOWNLOADS / "Tornado.2025.2160p.WEB"
    download(f"{item.name}/tornado.2025.2160p.web.mkv")

    with pytest.raises(sorter.Duplicate, match="already in the library: /mnt/movies/Tornado"):
        sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.2025.720p.web.mkv"]
    assert (item / ".duplicate").read_text() == "already in the library: /mnt/movies/Tornado (2025)/tornado.2025.720p.web.mkv\n"
    assert (item / "tornado.2025.2160p.web.mkv").exists()


def test_the_same_episode_in_another_quality_is_a_duplicate(library):
    library_file("series/The Bear (2022)/season_02/The.Bear.s02.e05.720p.x264.mkv")
    item = sorter.DOWNLOADS / "The.Bear.S02E05.1080p.WEB"
    download(f"{item.name}/the.bear.s02e05.1080p.mkv")

    with pytest.raises(sorter.Duplicate):
        sorter.file_into_library(item, sorter.plan(item))

    assert (item / ".duplicate").exists()


def test_an_episode_in_a_double_episode_file_is_a_duplicate(library):
    library_file("series/Modern Family (2009)/season_01/Modern.Family.s01.e01-e02.Pilot.mkv")
    item = sorter.DOWNLOADS / "Modern.Family.S01E02.1080p.WEB"
    download(f"{item.name}/modern.family.s01e02.1080p.mkv")

    with pytest.raises(sorter.Duplicate):
        sorter.file_into_library(item, sorter.plan(item))


def test_a_loose_duplicate_file_gets_no_marker(library):
    library_file("movies/Tornado (2025)/tornado.720p.mkv")
    item = download("Tornado.2025.1080p.mkv")

    with pytest.raises(sorter.Duplicate):
        sorter.file_into_library(item, sorter.plan(item))

    assert item.exists()
    assert list(sorter.DOWNLOADS.iterdir()) == [item]


def test_replace_marker_files_the_new_version_and_deletes_the_old_with_its_subtitles(library, caplog):
    caplog.set_level("INFO")
    old = library_file("movies/Tornado (2025)/tornado.2025.720p.web.mkv")
    library_file("movies/Tornado (2025)/tornado.2025.720p.web.en.srt")
    library_file("movies/Tornado (2025)/poster.jpg")
    item = sorter.DOWNLOADS / "Tornado.2025.2160p.WEB"
    download(f"{item.name}/tornado.2025.2160p.web.mkv", size=old.stat().st_size)
    download(f"{item.name}/.replace", size=0)

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == [
        "movies/Tornado (2025)/poster.jpg",
        "movies/Tornado (2025)/tornado.2025.2160p.web.mkv",
    ]
    assert not item.exists()
    assert "Replaced 2 old files with Tornado.2025.2160p.WEB" in caplog.text


def test_replace_overwrites_a_file_of_the_same_name(library):
    library_file("movies/Tornado (2025)/tornado.mkv", b"old")
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv", size=10)
    download(f"{item.name}/.replace", size=0)

    sorter.file_into_library(item, sorter.plan(item))

    assert (sorter.MOVIES / "Tornado (2025)" / "tornado.mkv").read_bytes() == b"x" * 10


def test_replace_refuses_a_video_much_shorter_than_the_old_one(library, host_paths):
    library_file("series/The Bear (2022)/season_02/The.Bear.s02.e05.720p.mkv", b"x" * 1800)
    item = sorter.DOWNLOADS / "The.Bear.S02E05.1080p.WEB"
    download(f"{item.name}/the.bear.s02e05.1080p.mkv", size=900)
    download(f"{item.name}/.replace", size=0)

    with pytest.raises(sorter.Duplicate, match="not replaced"):
        sorter.file_into_library(item, sorter.plan(item))

    assert (item / ".duplicate").read_text() == (
        "not replaced: the.bear.s02e05.1080p.mkv runs 15 min, "
        "/mnt/series/The Bear (2022)/season_02/The.Bear.s02.e05.720p.mkv runs 30 min\n"
    )
    assert len(library_files(library)) == 1


def test_replace_refuses_a_video_ffprobe_cannot_read(library, monkeypatch):
    library_file("movies/Tornado (2025)/tornado.720p.mkv")
    monkeypatch.setattr(sorter, "video_seconds", lambda path: None if path.is_relative_to(sorter.DOWNLOADS) else 5400)
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.1080p.mkv")
    download(f"{item.name}/.replace", size=0)

    with pytest.raises(sorter.Duplicate, match="can't read the length of tornado.1080p.mkv"):
        sorter.file_into_library(item, sorter.plan(item))


def test_a_game_already_in_the_library_is_a_duplicate_but_its_update_is_not(library):
    library_file("games/Phantom Blade Zero (2025)/Phantom Blade Zero.iso")
    item = sorter.DOWNLOADS / "Phantom Blade Zero update 301524 - 302256 - more games on GLOAD.cc"
    download(f"{item.name}/update.exe")

    sorter.file_into_library(item, sorter.plan(item))

    other = sorter.DOWNLOADS / "Phantom.Blade.Zero-RUNE"
    download(f"{other.name}/setup.exe")
    with pytest.raises(sorter.Duplicate):
        sorter.file_into_library(other, sorter.plan(other))


def test_replacing_a_game_keeps_its_updates_and_drops_empty_folders(library):
    library_file("games/Phantom Blade Zero (2025)/Phantom Blade Zero.iso")
    library_file("games/Phantom Blade Zero (2025)/redist/vcredist.exe")
    library_file("games/Phantom Blade Zero (2025)/update-301524-302256/update.exe")
    item = sorter.DOWNLOADS / "Phantom.Blade.Zero-RUNE"
    download(f"{item.name}/setup.exe")
    download(f"{item.name}/.replace", size=0)

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == [
        "games/Phantom Blade Zero (2025)/setup.exe",
        "games/Phantom Blade Zero (2025)/update-301524-302256/update.exe",
    ]


def test_watch_marks_a_duplicate_once_and_files_it_when_replace_is_added(library, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    library_file("movies/Tornado (2025)/tornado.720p.mkv", b"x" * 1000)
    download("Tornado.2025.1080p/tornado.1080p.mkv")

    def add_replace(round_number):
        if round_number == 5:
            download("Tornado.2025.1080p/.replace", size=0)

    run_rounds(monkeypatch, rounds=8, before_round=add_replace)

    assert caplog.text.count("Leaving Tornado.2025.1080p: already in the library") == 1
    assert library_files(library) == ["movies/Tornado (2025)/tornado.1080p.mkv"]


def test_a_first_version_logs_no_duplicate(library, caplog):
    caplog.set_level("INFO")
    item = sorter.DOWNLOADS / "Tornado.2025.2160p.WEB"
    download(f"{item.name}/tornado.2025.2160p.web.mkv")

    sorter.file_into_library(item, sorter.plan(item))

    assert "Duplicate" not in caplog.text


def test_a_new_episode_next_to_other_episodes_is_no_duplicate(library, caplog):
    caplog.set_level("INFO")
    season = sorter.SERIES / "The Bear (2022)" / "season_02"
    season.mkdir(parents=True)
    (season / "The Bear (2022) - S02E01.mkv").write_bytes(b"episode 1")
    item = sorter.DOWNLOADS / "The.Bear.S02E02.1080p.WEB"
    download(f"{item.name}/the.bear.s02e02.mkv")

    sorter.file_into_library(item, sorter.plan(item))

    assert "Duplicate" not in caplog.text


def test_file_into_library_never_overwrites(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    existing = sorter.MOVIES / "Tornado (2025)" / "tornado.mkv"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"already here")

    with pytest.raises(sorter.NotRecognised, match="already in the library"):
        sorter.file_into_library(item, sorter.plan(item))

    assert existing.read_bytes() == b"already here"
    assert item.exists()


def test_failed_move_removes_the_partial_copy_and_keeps_the_download(library, monkeypatch):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    video = download(f"{item.name}/tornado.mkv")

    def disk_full(source, destination):
        sorter.Path(destination).write_bytes(b"half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sorter.shutil, "copyfile", disk_full)
    with pytest.raises(sorter.MoveFailed, match="No space left on device"):
        sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == []
    assert video.exists()


def test_stop_during_the_copy_leaves_nothing_in_the_library(library, monkeypatch):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    video = download(f"{item.name}/tornado.mkv")

    def stopped_halfway(source, destination):
        sorter.Path(destination).write_bytes(b"half")
        sorter.stop(signal.SIGTERM, None)

    monkeypatch.setattr(sorter.shutil, "copyfile", stopped_halfway)
    with pytest.raises(SystemExit):
        sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == []
    assert video.exists()


def test_a_partial_copy_left_by_a_kill_does_not_block_the_next_attempt(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    leftover = sorter.MOVIES / "Tornado (2025)" / ".tornado.mkv.media-sorter.partial"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"half")

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]
    assert (sorter.MOVIES / "Tornado (2025)" / "tornado.mkv").read_bytes() == b"x" * 1000
    assert not item.exists()


def test_copying_into_a_folder_deletes_partial_copies_of_other_files(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    folder = sorter.MOVIES / "Tornado (2025)"
    folder.mkdir(parents=True)
    (folder / ".tornado.2160p.mkv.media-sorter.partial").write_bytes(b"half")
    (folder / ".tornado.nfo").write_bytes(b"not ours")

    sorter.file_into_library(item, sorter.plan(item))

    assert sorted(path.name for path in folder.iterdir()) == [".tornado.nfo", "tornado.mkv"]


def test_a_kill_after_the_copy_is_finished_on_the_next_attempt(library, caplog):
    caplog.set_level("INFO")
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    copied = sorter.MOVIES / "Tornado (2025)" / "tornado.mkv"
    copied.parent.mkdir(parents=True)
    copied.write_bytes(b"x" * 1000)

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]
    assert not item.exists()
    assert "Already filed Tornado.2025.1080p/tornado.mkv" in caplog.text


def test_failed_cleanup_still_counts_as_filed(library, monkeypatch, caplog):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")

    def permission_denied(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(sorter.shutil, "rmtree", permission_denied)
    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]
    assert "could not delete the download folder: Permission denied" in caplog.text


# Subtitles


def test_subtitles_next_to_an_episode_are_renamed_like_it(library):
    item = sorter.DOWNLOADS / "Modern.Family.S01.1080p.WEB.H264"
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.mkv")
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.en.srt")
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.de.forced.srt")
    download(f"{item.name}/modern.family.s01e02.1080p.web.h264.mkv")
    download(f"{item.name}/modern.family.s01e02.1080p.web.h264.srt")

    sorter.file_into_library(item, sorter.plan(item))

    season = "series/Modern Family (2009)/season_01"
    assert library_files(library) == [
        f"{season}/Modern.Family.s01.e01.Pilot.1080p.H264.de.forced.srt",
        f"{season}/Modern.Family.s01.e01.Pilot.1080p.H264.en.srt",
        f"{season}/Modern.Family.s01.e01.Pilot.1080p.H264.mkv",
        f"{season}/Modern.Family.s01.e02.The.Bicycle.Thief.1080p.H264.mkv",
        f"{season}/Modern.Family.s01.e02.The.Bicycle.Thief.1080p.H264.srt",
    ]
    assert not item.exists()


def test_subtitles_in_a_subs_folder_named_after_the_episode_take_their_language(library):
    item = sorter.DOWNLOADS / "Modern.Family.S01.1080p.WEB.H264"
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.mkv")
    download(f"{item.name}/modern.family.s01e02.1080p.web.h264.mkv")
    download(f"{item.name}/Subs/modern.family.s01e01.1080p.web.h264/2_English.srt")
    download(f"{item.name}/Subs/modern.family.s01e01.1080p.web.h264/3_English.srt")
    download(f"{item.name}/Subs/modern.family.s01e02.1080p.web.h264/2_German.srt")

    sorter.file_into_library(item, sorter.plan(item))

    season = "series/Modern Family (2009)/season_01"
    assert [name for name in library_files(library) if name.endswith(".srt")] == [
        f"{season}/Modern.Family.s01.e01.Pilot.1080p.H264.2.English.srt",
        f"{season}/Modern.Family.s01.e01.Pilot.1080p.H264.English.srt",
        f"{season}/Modern.Family.s01.e02.The.Bicycle.Thief.1080p.H264.German.srt",
    ]


def test_any_subtitle_of_a_single_movie_goes_with_it(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    download(f"{item.name}/Subs/English.srt")

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.English.srt", "movies/Tornado (2025)/tornado.mkv"]


def test_a_subtitle_that_fits_no_episode_keeps_the_download_folder(library, caplog):
    item = sorter.DOWNLOADS / "Modern.Family.S01.1080p.WEB.H264"
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.mkv")
    download(f"{item.name}/modern.family.s01e02.1080p.web.h264.mkv")
    download(f"{item.name}/commentary.srt")

    sorter.file_into_library(item, sorter.plan(item))

    assert [path.name for path in item.iterdir()] == ["commentary.srt"]
    assert "kept the download folder: 1 subtitle files fit no video, like commentary.srt" in caplog.text


# Skip marker while filing


def test_a_skip_marker_added_while_filing_stops_before_the_next_file(library, monkeypatch, caplog):
    caplog.set_level("INFO")
    item = sorter.DOWNLOADS / "Modern.Family.S01.1080p.WEB.H264"
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.mkv")
    download(f"{item.name}/modern.family.s01e02.1080p.web.h264.mkv")
    move = sorter.move_into_library

    def move_then_mark(source, destination):
        move(source, destination)
        (item / ".skip").touch()

    monkeypatch.setattr(sorter, "move_into_library", move_then_mark)
    sorter.file_into_library(item, sorter.plan(item))

    assert len(library_files(library)) == 1
    assert len(sorter.videos_in(item)) == 1 and (item / ".skip").exists()
    assert "Stopped filing Modern.Family.S01.1080p.WEB.H264: it got a .skip file, 1 of 2 files filed" in caplog.text


def test_a_skip_marker_added_during_the_last_file_keeps_the_download_folder(library, monkeypatch):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    download(f"{item.name}/tornado.nfo")
    move = sorter.move_into_library

    def move_then_mark(source, destination):
        move(source, destination)
        (item / ".skip").touch()

    monkeypatch.setattr(sorter, "move_into_library", move_then_mark)
    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]
    assert sorted(path.name for path in item.iterdir()) == [".skip", "tornado.nfo"]


# Watching


def test_watch_files_a_settled_download_and_rescans_plex(library, monkeypatch):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv")
    download("The.Bear.S02E05.1080p/the.bear.s02e05.mkv")

    rescans = run_rounds(monkeypatch, rounds=2)

    assert library_files(library) == [
        "movies/Tornado (2025)/tornado.mkv",
        "series/The Bear (2022)/season_02/The.Bear.s02.e05.1080p.mkv",
    ]
    assert rescans == [{"movie", "show"}]


def test_watch_waits_while_a_download_is_still_changing(library, monkeypatch):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv", size=100)

    def keep_growing(round_number):
        download("Tornado.2025.1080p/tornado.mkv", size=100 * round_number)

    run_rounds(monkeypatch, rounds=3, before_round=keep_growing)

    assert library_files(library) == []


def test_watch_waits_for_the_settle_time(library, monkeypatch):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 300)
    download("Tornado.2025.1080p/tornado.mkv")

    run_rounds(monkeypatch, rounds=3)

    assert library_files(library) == []


def test_watch_waits_for_part_files(library, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv")
    download("Tornado.2025.1080p/tornado.part2.rar.part")

    run_rounds(monkeypatch, rounds=3)

    assert library_files(library) == []
    assert caplog.text.count("Waiting for Tornado.2025.1080p: still downloading") == 1


def test_trigger_skips_the_settle_time(library, monkeypatch):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 300)
    download("Tornado.2025.1080p/tornado.mkv")

    def trigger(round_number):
        sorter.request_run_now(None, None)

    run_rounds(monkeypatch, rounds=2, before_round=trigger)

    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]


def test_skip_marker_keeps_a_download_out_until_it_is_deleted(library, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv")
    marker = download("Tornado.2025.1080p/.skip", size=0)

    def delete_marker_after_round_three(round_number):
        if round_number == 4:
            marker.unlink()

    run_rounds(monkeypatch, rounds=6, before_round=delete_marker_after_round_three)

    assert caplog.text.count("Skipping Tornado.2025.1080p: it has a .skip file") == 1
    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]


def test_skip_marker_keeps_a_settled_download_in_place(library, monkeypatch):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv")
    download("Tornado.2025.1080p/.skip", size=0)

    run_rounds(monkeypatch, rounds=4)

    assert library_files(library) == []


def test_unrecognised_download_is_reported_once_and_retried_after_a_trigger(library, monkeypatch, caplog):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Totally.Unknown.Game-ElAmigos/setup.exe")

    def trigger_in_round_four(round_number):
        if round_number == 4:
            sorter.request_run_now(None, None)

    run_rounds(monkeypatch, rounds=4, before_round=trigger_in_round_four)

    assert caplog.text.count("Leaving Totally.Unknown.Game-ElAmigos: IGDB has no game 'Totally Unknown Game'") == 2


def test_failed_move_is_logged_once(library, monkeypatch, caplog):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv")

    def read_only(source, destination):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(sorter.shutil, "copyfile", read_only)
    run_rounds(monkeypatch, rounds=4)

    assert caplog.text.count("Move failed for Tornado.2025.1080p") == 1
    assert "Read-only file system" in caplog.text


# Log lines


@pytest.fixture
def host_paths(monkeypatch):
    monkeypatch.setattr(sorter, "HOST_DOWNLOADS", "/mnt/shared/jdownloader")
    monkeypatch.setattr(sorter, "HOST_MOVIES", "/mnt/movies")
    monkeypatch.setattr(sorter, "HOST_SERIES", "/mnt/series")
    monkeypatch.setattr(sorter, "HOST_GAMES", "/mnt/games")


def test_shown_names_paths_as_the_host_sees_them(host_paths):
    assert sorter.shown(sorter.DOWNLOADS) == "/mnt/shared/jdownloader"
    assert sorter.shown(sorter.MOVIES / "Tornado (2025)" / "t.mkv") == "/mnt/movies/Tornado (2025)/t.mkv"
    assert sorter.shown(sorter.SERIES / "Elsbeth (2024)") == "/mnt/series/Elsbeth (2024)"


def test_shown_keeps_the_container_path_without_host_paths():
    assert sorter.shown(sorter.MOVIES / "Tornado (2025)") == str(sorter.MOVIES / "Tornado (2025)")


def test_startup_message(host_paths, monkeypatch):
    monkeypatch.setattr(sorter, "VERSION", "0.0.2")
    monkeypatch.setattr(sorter, "POLL_SECONDS", 30)
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 300)
    monkeypatch.setattr(sorter, "API_PORT", 14141)

    assert sorter.startup_message(3) == (
        "media-sorter 0.0.2: watching /mnt/shared/jdownloader (3 entries), checking every 30s, settle time 300s, "
        "API on port 14141"
    )
    assert "(1 entry)" in sorter.startup_message(1)


def test_moved_is_logged_after_the_move_with_the_host_path(library, host_paths, caplog):
    caplog.set_level("INFO")
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")

    sorter.file_into_library(item, sorter.plan(item))

    assert "Moved Tornado.2025.1080p/tornado.mkv -> /mnt/movies/Tornado (2025)/tornado.mkv" in caplog.text


def test_dry_run_says_would_move(library, host_paths, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(sorter, "DRY_RUN", True)
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")

    sorter.file_into_library(item, sorter.plan(item))

    assert "Would move Tornado.2025.1080p/tornado.mkv -> /mnt/movies/Tornado (2025)/tornado.mkv" in caplog.text
    assert "Moved" not in caplog.text


def test_nothing_is_logged_as_moved_when_it_is_already_in_the_library(library, host_paths, caplog):
    caplog.set_level("INFO")
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv")
    existing = sorter.MOVIES / "Tornado (2025)" / "tornado.mkv"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"already here")

    with pytest.raises(sorter.NotRecognised, match=r"already in the library: /mnt/movies/Tornado \(2025\)/tornado.mkv"):
        sorter.file_into_library(item, sorter.plan(item))

    assert "Moved" not in caplog.text


def test_unknown_movie_without_a_year_does_not_say_none(library):
    item = sorter.DOWNLOADS / "Totally.Unknown.Film.1080p"
    download(f"{item.name}/movie.mkv")

    with pytest.raises(sorter.NotRecognised) as error:
        sorter.plan(item)

    assert str(error.value) == "TMDb has no movie 'Totally Unknown Film'"


# Games


@pytest.mark.parametrize("release, title, group", [
    ("Baba.Is.You-ElAmigos", "Baba Is You", "ElAmigos"),
    ("Grand.Theft.Auto.IV.Complete.Edition-ElAmigos - more games on GLOAD.cc", "Grand Theft Auto IV", "ElAmigos"),
    ("Phantom.Blade.Zero.Deluxe.Edition.Hypervisor-ElAmigos - more games on GLOAD.cc", "Phantom Blade Zero", "ElAmigos"),
    ("Phantom Blade Zero - crack by voices38 - more games on GLOAD.cc", "Phantom Blade Zero", None),
    ("Phantom Blade Zero update 301524 - 302256 - more games on GLOAD.cc", "Phantom Blade Zero", None),
    ("Trees.Hate.You-TENOKE - more games on GLOAD.cc", "Trees Hate You", "TENOKE"),
    ("Well Dweller-ElAmigos - more games on GLOAD cc", "Well Dweller", "ElAmigos"),
    ("Undertale-ALiAS", "Undertale", "ALiAS"),
    ("Graveyard Keeper 2", "Graveyard Keeper 2", None),
    ("Hollow.Knight.v1.5.78.11833-GOG", "Hollow Knight", "GOG"),
    ("Elden Ring [FitGirl Repack]", "Elden Ring", None),
    ("Half-Life", "Half-Life", None),
    ("Marvels.Spider-Man", "Marvels Spider-Man", None),
])
def test_release_title_and_group(release, title, group):
    assert sorter.release_title_and_group(release) == (title, group)


def test_igdb_lookup_prefers_the_exact_name():
    assert sorter.igdb_lookup("Baba Is You") == "Baba Is You (2019)"


def test_igdb_lookup_prefers_the_main_game_over_a_mod_of_the_same_name():
    assert sorter.igdb_lookup("Hollow Knight") == "Hollow Knight (2017)"


def test_igdb_lookup_takes_the_best_answer_for_the_full_name():
    assert sorter.igdb_lookup("Graveyard Keeper 2") == "Graveyard Keeper II (2026)"


def test_igdb_lookup_with_words_left_out_needs_the_exact_name():
    assert sorter.igdb_lookup("Graveyard Something") is None
    assert sorter.igdb_lookup("Undertale Something") == "Undertale (2015)"


def test_plan_game_cleans_the_folder_and_names_the_image_after_game_and_group(library):
    item = sorter.DOWNLOADS / "Grand.Theft.Auto.IV.Complete.Edition-ElAmigos - more games on GLOAD.cc"
    download(f"{item.name}/Grand.Theft.Auto.IV.Complete.Edition-ElAmigos/gta4.iso")
    download(f"{item.name}/Grand.Theft.Auto.IV.Complete.Edition-ElAmigos/more games.url")

    assert [placement.destination for placement in sorter.plan(item)] == [
        sorter.GAMES / "Grand Theft Auto IV (2008)" / "Grand Theft Auto IV-ElAmigos.iso",
    ]


def test_plan_game_keeps_the_names_of_several_discs_and_other_files(library):
    item = sorter.DOWNLOADS / "Undertale-ALiAS"
    download(f"{item.name}/disc1.iso")
    download(f"{item.name}/disc2.iso")
    download(f"{item.name}/crack/steam_api.dll")

    assert sorted(placement.destination for placement in sorter.plan(item)) == [
        sorter.GAMES / "Undertale (2015)" / "crack" / "steam_api.dll",
        sorter.GAMES / "Undertale (2015)" / "disc1.iso",
        sorter.GAMES / "Undertale (2015)" / "disc2.iso",
    ]


def test_plan_game_without_a_group_names_the_image_after_the_game(library):
    item = sorter.DOWNLOADS / "Graveyard Keeper 2"
    download(f"{item.name}/gk2.iso")

    assert sorter.plan(item)[0].destination == sorter.GAMES / "Graveyard Keeper II (2026)" / "Graveyard Keeper II.iso"


def test_plan_game_files_every_game_in_a_folder_of_games(library):
    item = sorter.DOWNLOADS / "Games"
    download("Games/Baba Is You-ElAmigos/Baba.Is.You-ElAmigos/Baba Is You.iso")
    download("Games/Undertale-ALiAS/Undertale-ALiAS/undertale.iso")

    assert sorted(placement.destination for placement in sorter.plan(item)) == [
        sorter.GAMES / "Baba Is You (2019)" / "Baba Is You-ElAmigos.iso",
        sorter.GAMES / "Undertale (2015)" / "Undertale-ALiAS.iso",
    ]


@pytest.mark.parametrize("release, folder", [
    ("Phantom Blade Zero update 301524 - 302256 - more games on GLOAD.cc", "update-301524-302256"),
    ("Hollow.Knight.Update.v1.5.78-ElAmigos", "update-v1.5.78"),
    ("Wartales v1.0.2 to v1.0.3 Update-ElAmigos", "update-v1.0.2-v1.0.3"),
    ("Wartales.Update-ElAmigos", "update"),
    ("Phantom.Blade.Zero.Deluxe.Edition.Hypervisor-ElAmigos - more games on GLOAD.cc", None),
])
def test_update_folder_name(release, folder):
    assert sorter.update_folder_name(release) == folder


def test_plan_game_puts_an_update_into_its_own_folder_inside_the_game(library):
    (sorter.GAMES / "Phantom Blade Zero (2025)").mkdir()
    item = sorter.DOWNLOADS / "Phantom Blade Zero update 301524 - 302256 - more games on GLOAD.cc"
    download(f"{item.name}/update.exe")
    download(f"{item.name}/data.iso")

    assert sorted(placement.destination for placement in sorter.plan(item)) == [
        sorter.GAMES / "Phantom Blade Zero (2025)" / "update-301524-302256" / "data.iso",
        sorter.GAMES / "Phantom Blade Zero (2025)" / "update-301524-302256" / "update.exe",
    ]


def test_plan_game_reuses_a_folder_without_the_year(library):
    (sorter.GAMES / "Undertale").mkdir()
    item = sorter.DOWNLOADS / "Undertale-ALiAS"
    download(f"{item.name}/undertale.iso")

    assert sorter.plan(item)[0].destination == sorter.GAMES / "Undertale" / "Undertale-ALiAS.iso"


def test_plan_takes_a_game_with_cutscenes_for_a_game(library):
    item = sorter.DOWNLOADS / "Undertale-ALiAS"
    download(f"{item.name}/game/undertale.exe", size=5000)
    download(f"{item.name}/game/movies/intro.mp4", size=1000)

    assert {placement.plex_type for placement in sorter.plan(item)} == {None}


def test_plan_takes_a_movie_with_a_stray_installer_for_a_movie(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.mkv", size=5000)
    download(f"{item.name}/setup.exe")

    assert [placement.plex_type for placement in sorter.plan(item)] == ["movie"]


def test_plan_game_without_igdb_keys_leaves_the_download(library, monkeypatch):
    monkeypatch.setattr(sorter, "igdb_search", REAL_IGDB_SEARCH)
    monkeypatch.setattr(sorter, "IGDB_CLIENT_ID", "")
    item = sorter.DOWNLOADS / "Undertale-ALiAS"
    download(f"{item.name}/undertale.iso")

    with pytest.raises(sorter.NotRecognised, match="IGDB_CLIENT_ID is not set"):
        sorter.plan(item)


def test_watch_files_a_game_without_rescanning_plex(library, host_paths, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Undertale-ALiAS - more games on GLOAD.cc/Undertale-ALiAS/undertale.iso")
    download("Undertale-ALiAS - more games on GLOAD.cc/Undertale-ALiAS/readme.txt")

    rescans = run_rounds(monkeypatch, rounds=3)

    assert library_files(library) == ["games/Undertale (2015)/Undertale-ALiAS.iso", "games/Undertale (2015)/readme.txt"]
    assert not (sorter.DOWNLOADS / "Undertale-ALiAS - more games on GLOAD.cc").exists()
    assert rescans == []
    assert (
        "Moved Undertale-ALiAS - more games on GLOAD.cc/Undertale-ALiAS -> /mnt/games/Undertale (2015) (2 files)"
        in caplog.text
    )


def test_a_game_of_one_file_logs_its_new_name(library, host_paths, caplog):
    caplog.set_level("INFO")
    item = sorter.DOWNLOADS / "Undertale-ALiAS"
    download(f"{item.name}/undertale.iso")

    sorter.file_into_library(item, sorter.plan(item))

    assert "Moved Undertale-ALiAS/undertale.iso -> /mnt/games/Undertale (2015)/Undertale-ALiAS.iso" in caplog.text


def test_igdb_search_asks_for_a_token_once_and_renews_it_when_rejected(monkeypatch):
    monkeypatch.setattr(sorter, "IGDB_CLIENT_ID", "client")
    monkeypatch.setattr(sorter, "IGDB_CLIENT_SECRET", "secret")
    tokens = iter(["first", "second"])
    sent = []

    def fake_urlopen(request, data=None, timeout=None):
        if request == "https://id.twitch.tv/oauth2/token":
            assert b"client_secret=secret" in data
            return FakeResponse(json.dumps({"access_token": next(tokens)}).encode())
        sent.append(request.get_header("Authorization"))
        if len(sent) == 2:
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)
        return FakeResponse(b"[]")

    monkeypatch.setattr(sorter.urllib.request, "urlopen", fake_urlopen)
    REAL_IGDB_SEARCH("Undertale")
    REAL_IGDB_SEARCH("Undertale")

    assert sent == ["Bearer first", "Bearer first", "Bearer second"]


def test_igdb_token_stops_on_rejected_keys(monkeypatch):
    def rejected(url, data=None, timeout=None):
        raise urllib.error.HTTPError(url, 400, "Bad Request", {}, None)

    monkeypatch.setattr(sorter.urllib.request, "urlopen", rejected)
    with pytest.raises(SystemExit, match="Twitch rejected"):
        sorter.igdb_token()


# Plex


def test_refresh_plex_rescans_only_the_libraries_that_got_files(monkeypatch):
    monkeypatch.setattr(sorter, "PLEX_URL", "http://plex:32400")
    requested = []
    sections = {"MediaContainer": {"Directory": [
        {"key": "1", "type": "movie", "title": "Filme"},
        {"key": "2", "type": "show", "title": "Serien"},
        {"key": "3", "type": "artist", "title": "Musik"},
    ]}}

    def plex_request(path):
        requested.append(path)
        return sections if path == "/library/sections" else {}

    monkeypatch.setattr(sorter, "plex_request", plex_request)
    sorter.refresh_plex({"movie"})

    assert requested == ["/library/sections", "/library/sections/1/refresh"]


def test_refresh_plex_does_nothing_in_a_dry_run(monkeypatch):
    monkeypatch.setattr(sorter, "PLEX_URL", "http://plex:32400")
    monkeypatch.setattr(sorter, "DRY_RUN", True)
    monkeypatch.setattr(sorter, "plex_request", lambda path: pytest.fail("Plex was called"))

    sorter.refresh_plex({"movie"})


# API


@pytest.fixture
def api():
    server = sorter.serve_api(0)
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def call(url: str, body: bytes | None = None) -> tuple[int, dict]:
    request = sorter.urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with sorter.urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.load(error)


def identify(api: str, **fields) -> tuple[int, dict]:
    return call(f"{api}/identify", json.dumps(fields).encode())


def test_api_identifies_an_episode_with_the_converted_codec(library, host_paths, api):
    path = f"/mnt/shared/jdownloader/{TVS_SEASON}/tvs-mf-dd51-ded-dl-18p-azhd-x264-102.mkv"

    status, body = identify(api, path=path, codec="HEVC")

    assert status == 200
    assert body == {
        "kind": "episode", "tmdb_id": 1421, "series": "Modern Family", "year": 2009,
        "season": 1, "episodes": [2], "episode_title": "The Bicycle Thief",
        "resolution": "1080p", "codec": "HEVC",
        "file_name": "Modern.Family.s01.e02.The.Bicycle.Thief.1080p.HEVC.mkv",
        "library_folder": "/mnt/series/Modern Family (2009)/season_01",
    }


def test_api_reads_a_path_outside_the_downloads_by_its_last_folders(library, api):
    status, body = identify(api, path="/mnt/media/Elsbeth/Season 3/4sf-elsbeth-sd-s03e02.mkv")

    assert status == 200
    assert (body["series"], body["season"], body["episodes"]) == ("Elsbeth", 3, [2])


def test_api_takes_the_show_from_the_folder_above_a_season_folder(library, api):
    status, body = identify(api, path="/mnt/media/Modern Family (2009)/season_01/mf-101.mkv")

    assert status == 200
    assert (body["series"], body["season"], body["episodes"]) == ("Modern Family", 1, [1])


def test_api_takes_the_show_from_the_file_when_the_folder_above_a_season_folder_is_no_show(library, host_paths, api):
    path = "/mnt/shared/jdownloader/season_01/Modern.Family.s01.e02.The.Bicycle.Thief.1080p.H264.mkv"

    status, body = identify(api, path=path, codec="HEVC")

    assert status == 200
    assert body["file_name"] == "Modern.Family.s01.e02.The.Bicycle.Thief.1080p.HEVC.mkv"


def test_api_takes_the_show_from_a_file_name_with_a_group_tag_in_front(library, host_paths, api):
    status, body = identify(api, path="/mnt/shared/jdownloader/season_01/tvp-modern-family-s01e02-720p.mkv", codec="HEVC")

    assert status == 200
    assert body["file_name"] == "Modern.Family.s01.e02.The.Bicycle.Thief.720p.HEVC.mkv"


@pytest.mark.parametrize("title, show", [
    ("tvp-lucifer", "lucifer"),
    ("tvp-the-good-place", "the good place"),
    ("Spider-Man", None),
    ("modern family", None),
    ("Lucifer", None),
])
def test_without_group_tag_drops_a_short_tag_before_the_show(title, show):
    assert sorter.without_group_tag(title) == show


def test_api_answers_404_when_neither_the_folder_nor_the_file_names_a_known_show(library, api):
    status, body = identify(api, path="/mnt/media/Unknown Show/season_01/Other.Show.s01.e02.mkv")

    assert status == 404
    assert "TMDb has no series 'Other Show'" in body["error"]


def test_api_identifies_a_movie(library, api):
    status, body = identify(api, path="/x/Dune.Part.Two.2024.1080p.WEB-DL.x265-GRP/movie.mkv")

    assert status == 200
    assert (body["kind"], body["title"], body["year"], body["tmdb_id"]) == ("movie", "Dune Part Two", 2024, 102)
    assert body["file_name"] == "Dune Part Two (2024) 1080p HEVC.mkv"


def test_api_answers_404_for_what_tmdb_does_not_know(library, api):
    status, body = identify(api, path="/x/Unknown.Movie.1999.1080p.mkv")

    assert status == 404
    assert "TMDb has no movie" in body["error"]


def test_api_answers_502_when_tmdb_fails(library, api, monkeypatch):
    def failing_search(kind, params):
        raise urllib.error.URLError("unreachable")

    monkeypatch.setattr(sorter, "tmdb_search", failing_search)

    status, body = identify(api, path="/x/Dune.2021.mkv")

    assert status == 502
    assert "unreachable" in body["error"]


def test_api_takes_any_character_in_the_path(library, api):
    status, body = identify(api, path="/x/Dune & Co #1 +100%.2021/movie.mkv")

    assert status == 404
    assert "'Dune & Co 1' (2021)" in body["error"]


@pytest.mark.parametrize("body", [b"", b"not json", b"[]", b"{}", b'{"path": 5}', b'{"path": "/x.mkv", "codec": 1}'])
def test_api_answers_400_for_a_bad_request(api, body):
    assert call(f"{api}/identify", body)[0] == 400


def test_api_health_and_unknown_paths(api):
    assert call(f"{api}/health")[0] == 200
    assert call(f"{api}/identify")[0] == 404
    assert call(f"{api}/other", b"{}")[0] == 404


# One version per download


def test_swapping_skip_for_replace_gets_the_download_filed(library, monkeypatch):
    monkeypatch.setattr(sorter, "SETTLE_SECONDS", 0)
    download("Tornado.2025.1080p/tornado.mkv")
    skip = download("Tornado.2025.1080p/.skip", size=0)

    def swap_markers(round_number):
        if round_number == 3:
            skip.unlink()
            download("Tornado.2025.1080p/.replace", size=0)

    run_rounds(monkeypatch, rounds=6, before_round=swap_markers)

    assert library_files(library) == ["movies/Tornado (2025)/tornado.mkv"]


def test_an_episode_and_its_converted_copy_file_only_the_copy(library, caplog):
    item = sorter.DOWNLOADS / "Modern.Family.S01.1080p.WEB.H264"
    download(f"{item.name}/modern.family.s01e01.1080p.web.h264.mkv", size=3000)
    download(f"{item.name}/Modern.Family.s01.e01.Pilot.1080p.HEVC.mkv", size=1000)
    download(f"{item.name}/modern.family.s01e02.1080p.web.h264.mkv", size=3000)

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == [
        "series/Modern Family (2009)/season_01/Modern.Family.s01.e01.Pilot.1080p.HEVC.mkv",
        "series/Modern Family (2009)/season_01/Modern.Family.s01.e02.The.Bicycle.Thief.1080p.H264.mkv",
    ]
    assert (item / "modern.family.s01e01.1080p.web.h264.mkv").exists()
    assert "1 videos are other versions of what was filed" in caplog.text


def test_a_movie_and_its_converted_copy_file_only_the_copy(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.2025.1080p.x264.mkv", size=5000)
    download(f"{item.name}/Tornado (2025) 1080p HEVC.mkv", size=2000)

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/Tornado (2025) 1080p HEVC.mkv"]
    assert (item / "tornado.2025.1080p.x264.mkv").exists()


def test_a_small_hevc_trailer_does_not_take_the_movie_s_place(library):
    item = sorter.DOWNLOADS / "Tornado.2025.1080p"
    download(f"{item.name}/tornado.2025.1080p.x264.mkv", size=5000)
    download(f"{item.name}/trailer.x265.mkv", size=300)

    sorter.file_into_library(item, sorter.plan(item))

    assert library_files(library) == ["movies/Tornado (2025)/tornado.2025.1080p.x264.mkv"]
    assert not item.exists()


def test_an_episode_named_after_its_group_takes_the_show_from_its_folder(library):
    item = sorter.DOWNLOADS / "Modern Family"
    download(f"{item.name}/season_01/MF-hddl-S01E01.mkv")

    assert [placement.destination for placement in sorter.plan(item)] == [
        sorter.SERIES / "Modern Family (2009)" / "season_01" / "Modern.Family.s01.e01.Pilot.mkv",
    ]
