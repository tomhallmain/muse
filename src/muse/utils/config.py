import json
import os
import sys
import time

from lib.app_paths import configs_dir, resource_path, user_library_data_dir
from muse.utils.data_files import data_path
from muse.utils.globals import Globals, Topic
from lib.translations import I18N
from lib.utils import Utils
from lib.logging_setup import get_logger

# Get logger for this module
logger = get_logger(__name__)

CONFIG_EXAMPLE_PATH = data_path("config_example.json")

# Saving the settings stores bundled files and folders by absolute path, so a
# config.json can name them where an earlier version had them.
_FORMER_DATA_DIRS = (
    (resource_path("prompts"), data_path("prompts")),
    (resource_path("library_data", "data"), data_path()),
    (resource_path("muse", "data"), data_path()),
)


def _bundled_location(loc, exists):
    """*loc* if *exists* accepts it, else the bundled file or folder it names, else *loc*."""
    if exists(loc):
        return loc
    if not os.path.isabs(loc):
        candidates = [data_path(loc), resource_path(loc)]
    else:
        candidates = []
        path = os.path.realpath(loc)
        for former, current in _FORMER_DATA_DIRS:
            former = os.path.realpath(former)
            if os.path.normcase(os.path.join(path, "")).startswith(os.path.normcase(os.path.join(former, ""))):
                candidates.append(os.path.normpath(os.path.join(current, os.path.relpath(path, former))))
    return next((c for c in candidates if exists(c)), loc)


class Config:
    CONFIGS_DIR_LOC = configs_dir()

    @staticmethod
    def resolve_config_path():
        """Resolve the active config file path, preferring config.json."""
        configs = [f.path for f in os.scandir(configs_dir()) if f.is_file() and f.path.endswith(".json")]
        config_path = None
        for candidate in configs:
            if os.path.basename(candidate) == "config.json":
                config_path = candidate
                break
            config_path = candidate
        if config_path is None:
            config_path = CONFIG_EXAMPLE_PATH
        return config_path

    def __init__(self, config_path=None):
        self.dict = {}
        self.changed_values = set()  # Track which values have been modified
        # Every key passed to set_values/set_directories/set_filepaths, i.e. the
        # settings backed by the config file. Collected as they are registered so
        # a new setting is picked up here without a second list to maintain.
        self.known_keys = set()
        self.foreground_color = "white"
        self.background_color = "#2596BE"
        self.directories = []
        self.dj_personas = []
        self.muse_config = {
            Globals.ConfigKeys.ENABLE_PREPARATION: True,
            Globals.ConfigKeys.PREPARATION_STARTS_MINUTES_FROM_END: 2,
            Globals.ConfigKeys.PREPARATION_STARTS_AFTER_SECONDS_SLEEP: 10,
            Globals.ConfigKeys.CHANCE_SPEAK_AFTER_TRACK: 0.3,
            Globals.ConfigKeys.CHANCE_SPEAK_BEFORE_TRACK: 0.3,
            Globals.ConfigKeys.TOPIC_DISCUSSION_CHANCE_FACTOR: 0.2,
            Globals.ConfigKeys.MIN_SECONDS_BETWEEN_SPOTS: 500,
        }
        # DJ speech refused by the speech gate because a track was playing: show a
        # toast, and "drop", "keep_copy" or "defer" it (see src/muse/tts/speech_gate.py).
        self.muse_dropped_speech_toast = True
        self.muse_dropped_speech_handling = "drop"
        self.save_tts_output_topics = [Topic.LANGUAGE_LEARNING.value, Topic.POEM.value, Topic.RANDOM_WIKI_ARTICLE.value, Topic.APHORISM.value]
        self.prompts_directory = data_path(Globals.DEFAULT_PROMPTS_DIRECTORY)
        self.tongue_twisters_dir = None
        self.artists_file = "artists.json"
        self.forms_file = "forms.json"
        self.genres_file = "genres.json"
        self.instruments_file = "instruments.json"

        self.open_weather_city = "Washington"
        self.open_weather_api_key = None
        self.news_api_key = None
        self.lastfm_api_key = None
        self.library_extender_key = None
        self.news_api_source_trustworthiness = {}
        # Reddit top submissions. The subreddit list is the whole source
        # allowlist for the topic: an open firehose cannot be filtered into
        # safety by keyword matching, so r/all is never read. Credentials are
        # optional -- without them the public listing is used instead.
        self.reddit_client_id = None
        self.reddit_client_secret = None
        self.reddit_subreddits = [
            "askhistorians", "classicalmusic", "musictheory", "cooking",
            "woodworking", "gardening", "birding", "cartography",
        ]
        self.reddit_min_score = 50
        self.reddit_max_age_hours = 24
        # Bluesky feed generators, by AT-URI. The feed list is the whole source
        # allowlist for the topic. Credentials are optional: without them the
        # public AppView is read, which needs no account. Verify the default
        # feed URI resolves before relying on it -- an unknown feed fails the
        # topic with a message naming this setting.
        self.bluesky_feeds = [
            "at://did:plc:z72i7hdynmk6r22z27h6tvur/app.bsky.feed.generator/whats-hot",
        ]
        self.bluesky_handle = None
        self.bluesky_app_password = None
        self.bluesky_languages = ["en"]
        self.bluesky_min_score = 100
        self.bluesky_max_age_hours = 24
        # Mastodon trending posts. The instance is the whole source allowlist
        # for the topic, so it is also what a blacklisted source name matches.
        self.mastodon_instance = "mastodon.social"
        # Trending feeds are multilingual; a post with no language set is kept.
        self.mastodon_languages = ["en"]
        self.mastodon_min_score = 5
        self.mastodon_max_age_hours = 24
        # Shared by every social source. A set that lost more than the ratio to
        # filtering is a biased remnant, so the topic is abandoned instead.
        self.social_min_surviving_items = 3
        self.social_max_rejection_ratio = 0.4
        # List of {"language_code": str, "level": str} the listener is currently learning.
        self.muse_language_learning_languages = []
        # Interface language. Absent from the file means the language chosen at
        # startup from the operating system, which I18N has already installed.
        self.locale = I18N.locale or Utils.get_default_user_language() or "en"
        self.debug = False

        # "ollama", "openai_compatible" (Basalt, llama.cpp, LM Studio, vLLM,
        # hosted APIs) or "anthropic". An empty URL is the backend's default.
        self.llm_backend = "ollama"
        self.llm_base_url = ""
        # Only a way in: src/muse/utils/llm_secrets.py moves a key entered here into
        # encrypted storage.
        self.llm_api_key = ""
        # Empty: the first model the server lists.
        self.llm_model_name = ""
        # For extension searches and scoring. Empty: llm_model_name.
        self.llm_scoring_model = ""
        # Upper bounds for a whole generation.
        self.llm_timeout_seconds = 180.0
        self.llm_scoring_timeout_seconds = 30.0
        # Requests sent to the server at once; match the server's own limit.
        self.llm_max_concurrent_requests = 1
        # Ollama only: context size in tokens (0 = the model's default) and how
        # long the model stays loaded ("" = the server's default, e.g. "10m", or
        # seconds; -1 = always).
        self.llm_context_length = 0
        self.llm_keep_alive = ""
        # Requests per day to a server on another machine; 0 = no limit.
        self.llm_daily_request_limit = 0
        self.llm_use_streaming = False
        self.llm_stream_redundancy = False
        # None: no limit.
        self.llm_thinking_budget_chars = None
        # Writes prompts and responses to a JSON file in the cache dir.
        self.llm_track_prompts_and_responses = False

        self.text_cleaner_ruleset = []
        # Named rule lists a TTS invocation can opt into (TTSConfig.text_profiles),
        # same schema as text_cleaner_ruleset entries.
        self.text_cleaner_profiles = {}
        self.number_words = {}  # Locale-specific number word configurations
        self.coqui_tts_location = ""
        self.coqui_tts_model = ("tts_models/multilingual/multi-dataset/xtts_v2", "Royston Min", "en")
        self.tts_provider = "coqui"
        # Kokoro
        self.kokoro_model = "kokoro-v1.0"
        self.kokoro_voice = "af_heart"
        # F5-TTS
        self.f5tts_model = "F5TTS_v1_Base"
        self.f5tts_reference_audio = None   # path to reference WAV
        self.f5tts_reference_text = ""      # optional; auto-transcribed if empty
        # MaskGCT
        self.maskgct_reference_audio = None  # path to reference WAV
        self.maskgct_language = "en"
        # Piper
        self.piper_model_path = None         # path to a specific .onnx model file (optional)
        self.piper_voices_dir = None         # directory for auto-downloaded voice models
        self.piper_quality = "medium"        # preferred quality tier: x_low / low / medium / high
        self.piper_auto_download = True      # download a voice automatically if piper_model_path is unset
        # Zonos (Zyphra)
        self.zonos_model = "Zyphra/Zonos-v0.1-transformer"
        self.zonos_reference_audio = None   # path to reference clip (10–30 s)
        self.zonos_language = "en"          # default when not overridden by persona
        self.max_chunk_tokens = 200

        self.enable_dynamic_volume = True
        self.enable_library_extender = False
        self.auto_file_extensions = False
        self.auto_file_extensions_genres = []
        self.embed_extension_artwork = True
        self.enable_long_track_splitting = False
        self.show_videos_in_main_window = False
        self.auto_fix_vlc_plugin_cache = True
        self.long_track_splitting_time_cutoff_minutes = 20
        self.play_videos_in_separate_window = False
        self.spinning_record_videos = True
        # Which segment of a combined artist tag ("Berlin Philharmonic; Karajan") is the
        # main credit. False takes the first, matching pop convention; True takes the
        # last, matching the classical convention of listing the ensemble before the
        # soloist or conductor.
        self.main_artist_prefers_last_segment = False
        # Propagate the best artwork on an album to its other tracks. This writes to
        # the files in the library, so it is worth being deliberate about.
        self.auto_fix_album_artwork = False
        # Whether upcoming tracks are reordered to sit better with what was
        # searched for or is already playing. "off" leaves the existing order
        # alone. There is no "prefer varied" state: keeping things fresh is done
        # by pushing back what has been over-heard, not by inverting this.
        self.affinity_preference = "on"

        # Extension tunables. Defaults match the values these settings replaced,
        # so exposing them changed no behaviour. Bounded ranges are one [min, max]
        # key rather than two, to keep the key count down.
        self.extension_cycle_wait_minutes = [60, 90]
        # How long a candidate stays visible for rejection before it downloads.
        self.extension_pending_review_seconds = [1000, 2000]
        # Allowed track length. -1 as the maximum means no ceiling, matching how
        # an unset duration is spelled elsewhere; 0 would read as a bound below
        # the minimum. Default maximum is 3 hours.
        self.extension_track_duration_seconds = [120, 10800]
        self.extension_allow_emoji_titles = False
        self.extension_enable_llm_scoring = True
        self.extension_enable_embedding_scoring = True
        self.extension_history_max_length = 100000
        self.playlist_recently_played_check_count = 1000
        # A track counts as played once this fraction of its length has been
        # heard. If the cap is above 0, hearing that many seconds is always
        # enough, however long the track.
        self.play_count_threshold_ratio = 0.5
        self.play_count_threshold_cap_seconds = 0
        self.max_search_results = 200
        self.max_recent_searches = 200
        # Blend a text-embedding similarity into the search window's result
        # ordering. Off means the purely lexical order, which is also what an
        # absent sentence-transformers package leaves. Worth turning off where
        # the first search of a session should not pay for loading torch.
        self.search_enable_embedding_ranking = True
        # Return tracks whose field value reads as close to the query even where
        # it does not contain it literally. Unlike the ranking above, this needs
        # a vector per track, built once in the background and kept on disk.
        self.search_enable_semantic_recall = True
        # Fields worth a vector per track. Title, artist and album carry values
        # distinct enough per track to be worth one; the remaining fields are
        # short controlled vocabulary, where far fewer distinct values cover the
        # library and the index is mostly duplication.
        self.search_semantic_fields = ["title", "artist", "album"]
        self.search_semantic_top_k = 25
        # A candidate is kept while it stays within this much of the best
        # candidate for the same query. Relative because the cosine scale shifts
        # from query to query, so one fixed threshold is either too tight or too
        # loose depending on what was typed.
        self.search_semantic_relative_floor = 0.15
        # The sanity gate under that margin, not the working cutoff: without it a
        # query with no neighbours at all still returns its least-bad ones, every
        # score being within the margin of a bad best score.
        self.search_semantic_min_score = 0.25

        self.server_port = 6000
        self.server_password = "<PASSWORD>"
        self.server_host = "localhost"

        self.radio_watchlist_enabled = False
        self.radio_watchlist_cooldown_minutes = 30
        self.radio_watchlist_max_stations = 10
        # A stream title counts as heard once it has played this long.
        self.radio_heard_min_seconds = 60
        # Discovery ("novel" watch entries). The suggestion cooldown is the
        # minimum gap between any two suggestions, across all stations.
        self.radio_novelty_warmup_minutes = 60
        self.radio_novelty_suggestion_cooldown_minutes = 10
        self.radio_novelty_seen_titles_per_station = 2000
        self.radio_novelty_non_track_patterns = [
            "werbung", "nachrichten", "news", "advert", "commercial",
            "jingle", "station id", "http", "www.",
        ]
        self.radio_novelty_classical_tags = [
            "classical", "klassik", "klassisch", "classique", "clasica", "clasico",
            "classica", "baroque", "barock", "opera", "oper", "symphonic", "chamber",
        ]

        self.config_path = config_path
        if self.config_path is None:
            self.config_path = Config.resolve_config_path()

        try:
            self.dict = json.load(open(self.config_path, "r", encoding="utf-8"))
        except Exception as e:
            logger.error(e)
            logger.warning("Unable to load config. Ensure config.json file settings are correct.")

        self.set_values(str,
            "affinity_preference",
            "muse_dropped_speech_handling",
            "foreground_color",
            "background_color",
            "artists_file",
            "forms_file",
            "genres_file",
            "instruments_file",
            "open_weather_city",
            "open_weather_api_key",
            "news_api_key",
            "lastfm_api_key",
            "library_extender_key",
            "reddit_client_id",
            "reddit_client_secret",
            "bluesky_handle",
            "bluesky_app_password",
            "mastodon_instance",
            "llm_backend",
            "llm_base_url",
            "llm_api_key",
            "llm_model_name",
            "llm_scoring_model",
            "llm_keep_alive",
            "tts_provider",
            "kokoro_model",
            "kokoro_voice",
            "f5tts_model",
            "f5tts_reference_text",
            "maskgct_language",
            "zonos_model",
            "zonos_language",
            "piper_quality",
            "locale",
        )
        self.set_values(int,
            "max_chunk_tokens",
            "long_track_splitting_time_cutoff_minutes",
            "extension_history_max_length",
            "playlist_recently_played_check_count",
            "play_count_threshold_cap_seconds",
            "max_recent_searches",
            "max_search_results",
            "search_semantic_top_k",
            "radio_watchlist_cooldown_minutes",
            "radio_watchlist_max_stations",
            "radio_heard_min_seconds",
            "radio_novelty_warmup_minutes",
            "radio_novelty_suggestion_cooldown_minutes",
            "radio_novelty_seen_titles_per_station",
            "reddit_min_score",
            "reddit_max_age_hours",
            "bluesky_min_score",
            "bluesky_max_age_hours",
            "mastodon_min_score",
            "mastodon_max_age_hours",
            "social_min_surviving_items",
            "llm_thinking_budget_chars",
            "llm_max_concurrent_requests",
            "llm_context_length",
            "llm_daily_request_limit",
        )
        self.set_values(list,
            "directories",
            "text_cleaner_ruleset",
            "coqui_tts_model",
            "save_tts_output_topics",
            "dj_personas",
            "auto_file_extensions_genres",
            "muse_language_learning_languages",
            "extension_cycle_wait_minutes",
            "extension_pending_review_seconds",
            "extension_track_duration_seconds",
            "search_semantic_fields",
            "mastodon_languages",
            "reddit_subreddits",
            "bluesky_feeds",
            "bluesky_languages",
            "radio_novelty_non_track_patterns",
            "radio_novelty_classical_tags",
        )
        self.set_values(float,
            "play_count_threshold_ratio",
            "search_semantic_relative_floor",
            "search_semantic_min_score",
            "social_max_rejection_ratio",
            "llm_timeout_seconds",
            "llm_scoring_timeout_seconds",
        )
        self.set_values(bool,
            "enable_dynamic_volume",
            "enable_library_extender",
            "auto_file_extensions",
            "embed_extension_artwork",
            "enable_long_track_splitting",
            "play_videos_in_separate_window",
            "spinning_record_videos",
            "main_artist_prefers_last_segment",
            "auto_fix_album_artwork",
            "extension_allow_emoji_titles",
            "extension_enable_llm_scoring",
            "extension_enable_embedding_scoring",
            "search_enable_embedding_ranking",
            "search_enable_semantic_recall",
            "muse_dropped_speech_toast",
            "auto_fix_vlc_plugin_cache",
            "piper_auto_download",
            "llm_use_streaming",
            "llm_stream_redundancy",
            "llm_track_prompts_and_responses",
            "radio_watchlist_enabled",
            "debug",
            "show_videos_in_main_window",
        )
        self.set_values(dict,
            "muse_config",
            "news_api_source_trustworthiness",
            "number_words",
            "text_cleaner_profiles",
        )
        self.set_directories(
            "prompts_directory",
            "tongue_twisters_dir",
            "coqui_tts_location",
            "piper_voices_dir",
        )
        self.set_filepaths(
            "f5tts_reference_audio",
            "maskgct_reference_audio",
            "zonos_reference_audio",
            "piper_model_path",
            "artists_file",
            "forms_file",
            "genres_file",
            "instruments_file",
        )

        i = 0
        while i < len(self.directories):
            d = self.directories[i]
            try:
                if (
                    sys.platform == "win32"
                    and not d.startswith("C:\\")
                    and not d.startswith("{HOME}")
                    and not d.startswith("~")
                ):
                    pass
                elif not os.path.isdir(d):
                    d = self.validate_and_set_directory(d, override=True)
                    self.directories[i] = d if d is None else os.path.normpath(os.path.realpath(d))
            except Exception as e:
                pass
            i += 1

        self.coqui_tts_model = tuple(self.coqui_tts_model)

        # One-time migration from the legacy single language/level keys (pre-dates
        # muse_language_learning_languages). Reads straight from the loaded JSON
        # dict rather than instance attributes, since those legacy keys no longer
        # have a home on Config itself. Keyed on the new field's *absence* from the
        # file (not just an empty list) -- an explicit [] means the user disabled
        # language learning and must stay disabled even if legacy keys linger.
        if "muse_language_learning_languages" not in self.dict and self.dict.get("muse_language_learning_language"):
            self.muse_language_learning_languages = [{
                "language_code": Utils.get_language_code_for_name(self.dict["muse_language_learning_language"]),
                "level": self.dict.get("muse_language_learning_language_level") or "intermediate",
            }]

        saved_locale = self.dict.get("locale")
        if isinstance(saved_locale, str) and saved_locale.strip() and saved_locale.strip() != I18N.locale:
            I18N.install_locale(saved_locale.strip(), verbose=False)
            self.locale = saved_locale.strip()

    def get_config_value(self, key):
        """Get a configuration value by key"""
        return getattr(self, key, None)

    def get_int(self, key, default=0):
        """Get an int config value, falling back to *default* if unusable.

        Values saved from a settings window are stored as the widget's text and
        stay strings until the next config reload, so readers that need a number
        must convert rather than assume.
        """
        value = getattr(self, key, default)
        try:
            return int(value)
        except (TypeError, ValueError):
            logger.warning(f"Invalid value for {key}, using {default}: {value}")
            return default

    def get_int_range(self, key, default_min=0, default_max=0):
        """Get a bounded range stored as a single ``[min, max]`` key.

        Ranges are one key rather than a pair so the two halves cannot drift
        apart in the config file. Returns the defaults for anything unusable --
        a missing key, a wrong length, or non-numeric entries.
        """
        value = getattr(self, key, None)
        try:
            low, high = value
            return int(low), int(high)
        except (TypeError, ValueError):
            logger.warning(
                f"Invalid range for {key}, using [{default_min}, {default_max}]: {value}"
            )
            return default_min, default_max

    def set_config_value(self, key, value):
        """Set a configuration value by key"""
        if key == "directories" and isinstance(value, list):
            value = [self._resolve_saved_location(key, item) for item in value]
        elif isinstance(value, str):
            value = self._resolve_saved_location(key, value)
        if hasattr(self, key):
            current_value = getattr(self, key)
            if current_value != value:  # Only update if value actually changed
                setattr(self, key, value)
                self.dict[key] = value
                self.changed_values.add(key)
                return True
        return False

    def has_changes(self):
        """Check if there are any unsaved changes"""
        return len(self.changed_values) > 0

    def clear_changes(self):
        """Clear the changed values tracking"""
        self.changed_values.clear()

    def fill_missing_defaults(self):
        """Add any known setting the config file is missing, at its default value.

        A file written before a setting existed otherwise never gains it, leaving
        the setting invisible and uneditable outside this class. Returns the keys
        that were added.

        Keys currently holding None are skipped: set_values() coerces by type on
        load, so a null written here would read back as the string "None".
        """
        added = []
        for key in sorted(self.known_keys):
            if key in self.dict:
                continue
            value = getattr(self, key, None)
            if value is None:
                continue
            self.dict[key] = value
            added.append(key)
        if added:
            logger.info(f"Adding {len(added)} missing config keys at their defaults: {', '.join(added)}")
        return added

    def save_config(self):
        """Save updated configuration to file"""
        self.fill_missing_defaults()
        # Create temporary swap file path
        swap_path = os.path.join(Config.CONFIGS_DIR_LOC, f"config_swap_{int(time.time())}.json")
        
        # The bundled example is only a fallback for reading; saving it would
        # overwrite the repository's template with the user's settings.
        target_path = self.config_path
        if os.path.normcase(os.path.abspath(target_path)) == os.path.normcase(os.path.abspath(CONFIG_EXAMPLE_PATH)):
            target_path = os.path.join(Config.CONFIGS_DIR_LOC, "config.json")

        # Write to swap file
        try:
            with open(swap_path, 'w', encoding='utf-8') as f:
                json.dump(self.dict, f, indent=4, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to write temporary configuration: {e}")
            if os.path.exists(swap_path):
                os.remove(swap_path)
            return False

        # Validate the swap file by creating a new Config instance
        try:
            test_config = Config(config_path=swap_path)
        except Exception as e:
            logger.error(f"Invalid configuration in swap file: {e}")
            os.remove(swap_path)
            return False

        # Write to actual config file
        try:
            Utils.copy_file(swap_path, target_path, overwrite_existing=True)
        except Exception as e:
            logger.error(f"Failed to write final configuration: {e}")
            os.remove(swap_path)
            return False

        # Clean up swap file and clear changes
        os.remove(swap_path)
        self.config_path = target_path
        self.clear_changes()
        return True

    def create_from_example(self):
        """Create a new config.json from config_example.json"""
        try:
            with open(CONFIG_EXAMPLE_PATH, 'r', encoding='utf-8') as f:
                self.dict = json.load(f)
            self.config_path = os.path.join(Config.CONFIGS_DIR_LOC, "config.json")
            return self.save_config()
        except Exception as e:
            logger.error(f"Failed to create config from example: {e}")
            return False

    def get_all_config_values(self):
        """Get all configuration values as a dictionary"""
        return {key: getattr(self, key) for key in self.dict.keys() if hasattr(self, key)}

    @staticmethod
    def expand_config_location(loc):
        """Expand ``~`` and ``{HOME}`` and normalize separators.

        ``os.path.expanduser`` only treats a leading ``~`` as the home directory.
        ``{HOME}`` is the placeholder older config files use for the same thing.
        """
        if loc is None:
            return loc
        loc = str(loc).strip()
        if "{HOME}" in loc:
            loc = loc.replace("{HOME}", os.path.expanduser("~"))
        loc = os.path.expanduser(loc)
        if sys.platform != "win32" and "\\" in loc:
            loc = loc.replace("\\", "/")
        return loc

    def validate_and_set_directory(self, key, override=False):
        loc = key if override else self.dict[key]
        if loc and str(loc).strip() != "":
            loc = Config.expand_config_location(loc)
            # A relative default such as "prompts" names a bundled dir.
            loc = _bundled_location(loc, os.path.isdir)
            if not os.path.isdir(loc):
                raise Exception(f"Invalid location provided for {key}: {loc}")
            return loc
        return None

    def validate_and_set_filepath(self, key):
        filepath = self.dict[key]
        if filepath and str(filepath).strip() != "":
            filepath = Config.expand_config_location(filepath)
            if not os.path.isfile(filepath) and not os.path.isabs(filepath):
                # User files first; the bundled templates (*_example.json) follow below.
                for base in (configs_dir(), user_library_data_dir()):
                    try_path = os.path.join(base, filepath)
                    if os.path.isfile(try_path):
                        filepath = try_path
                        break
            filepath = _bundled_location(filepath, os.path.isfile)
            if not os.path.isfile(filepath):
                raise Exception(f"Invalid location provided for {key}: {filepath}")
            return filepath
        return None

    def _resolve_saved_location(self, key, value):
        """Expand a directory or file the user typed, when that path exists.

        A value that does not exist yet is kept as typed, so the settings field
        can show it again. ``~`` and ``{HOME}`` in a path that does exist are
        stored as the expanded path the rest of the app can open.
        """
        if not isinstance(value, str) or not value.strip():
            return value
        directory_keys = getattr(self, "_directory_keys", ())
        file_keys = getattr(self, "_file_keys", ())
        if key not in directory_keys and key not in file_keys and key != "directories":
            return value
        loc = Config.expand_config_location(value)
        if key in file_keys:
            exists = os.path.isfile(loc)
        else:
            loc = _bundled_location(loc, os.path.isdir)
            exists = os.path.isdir(loc)
        if not exists:
            return value
        return os.path.normpath(os.path.realpath(loc))

    def set_directories(self, *directories):
        self.known_keys.update(directories)
        self._directory_keys = set(directories)
        for directory in directories:
            try:
                setattr(self, directory, self.validate_and_set_directory(directory))
            except Exception as e:
                logger.warning(e)
                logger.warning(f"Failed to set {directory} from config.json file. Ensure the key is set.")

    def set_filepaths(self, *filepaths):
        self.known_keys.update(filepaths)
        self._file_keys = set(filepaths)
        for filepath in filepaths:
            try:
                setattr(self, filepath, self.validate_and_set_filepath(filepath))
            except Exception as e:
               logger.warning(e)
               logger.warning(f"Failed to set {filepath} from config.json file. Ensure the key is set.")

    def set_values(self, type, *names):
        self.known_keys.update(names)
        for name in names:
            # A file written before a setting existed keeps that setting's default.
            if name not in self.dict:
                continue
            if type:
                try:
                    setattr(self, name, type(self.dict[name]))
                except Exception as e:
                    logger.error(e)
                    logger.warning(f"Failed to set {name} from config.json file. Ensure the value is set and of the correct type.")
            else:
                try:
                    setattr(self, name, self.dict[name])
                except Exception as e:
                    logger.error(e)
                    logger.warning(f"Failed to set {name} from config.json file. Ensure the key is set.")


    def get_subdirectories(self):
        subdirectories = {}
        for directory in self.directories:
            try:
                this_dir_subdirs = [os.path.join(directory, d) for d in os.listdir(directory) if os .path.isdir(os.path.join(directory, d))]
                if len(this_dir_subdirs) == 0:
                    subdirectories[directory] = os.path.basename(directory)
                else:
                    for d in this_dir_subdirs:
                        subdirectories[d] = os.path.join(os.path.basename(directory), os.path.basename(d))
            except Exception:
                pass
        return subdirectories

    def get_all_directories(self):
        subdirectories_map = self.get_subdirectories()
        return list(subdirectories_map.keys())

    def matches_master_directory(self, directory):
        directory = os.path.normpath(os.path.realpath(directory))
        for d in self.directories:
            if d == directory:
                return True
        return False



config = Config()
