from enum import Enum
import os
from typing import Any, NamedTuple, Optional

from lib.logging_setup import get_logger
from lib.translations import I18N

_ = I18N._

logger = get_logger(__name__)


class Globals:
    HOME = os.path.expanduser("~")
    DELAY_TIME_SECONDS = 5
    DEFAULT_VOLUME_THRESHOLD = 60
    
    # Directory and file constants
    DEFAULT_PROMPTS_DIRECTORY = "prompts"
    
    # Configuration key constants
    class ConfigKeys:
        ENABLE_PREPARATION = "enable_preparation"
        PREPARATION_STARTS_MINUTES_FROM_END = "preparation_starts_minutes_from_end"
        PREPARATION_STARTS_AFTER_SECONDS_SLEEP = "preparation_starts_after_seconds_sleep"
        CHANCE_SPEAK_AFTER_TRACK = "chance_speak_after_track"
        CHANCE_SPEAK_BEFORE_TRACK = "chance_speak_before_track"
        TOPIC_DISCUSSION_CHANCE_FACTOR = "topic_discussion_chance_factor"
        MIN_SECONDS_BETWEEN_SPOTS = "min_seconds_between_spots"

    @classmethod
    def set_delay(cls, delay=5):
        cls.DELAY_TIME_SECONDS = int(delay)

    @classmethod
    def set_volume(cls, volume=60):
        cls.DEFAULT_VOLUME_THRESHOLD = int(volume)


class MediaFileType(Enum):
    MKV = '.MKV'
    MP4 = '.MP4'
    MOV = '.MOV'
    WEBM = '.WEBM'
    FLV = '.FLV'
    AVI = '.AVI'
    WMV = '.WMV'
    VOB = '.VOB'
    MPG = '.MPG'
    ASF = '.ASF'
    MP3 = '.MP3'
    OGG = '.OGG'
    AAC = '.AAC'
    FLAC = '.FLAC'
    ALAC = '.ALAC'
    WAV = '.WAV'
    AIFF = '.AIFF'
    TTA = '.TTA'
    M4A = '.M4A'
    MP2 = '.MP2'
    MP1 = '.MP1'
    AU = '.AU'
    S3M = '.S3M'
    IT = '.IT'
    XM = '.XM'
    MOD = '.MOD'
    MIDI = '.MIDI'
    MID = '.MID'
    WMA = '.WMA'
    OGG_OPUS = '.OGG_OPUS'
    WEBM_VP8 = '.WEBM_VP8'
    OPUS = '.OPUS'

    @classmethod
    def is_media_filetype(cls, filename):
        f = filename.upper()
        for e in cls:
            if f.endswith(e.value):
                return True
        return False


class PlaylistSortType(Enum):
    RANDOM = 'RANDOM'
    SEQUENCE = 'SEQUENCE'
    ALBUM_SHUFFLE = 'ALBUM_SHUFFLE'
    ARTIST_SHUFFLE = 'ARTIST_SHUFFLE'
    COMPOSER_SHUFFLE = 'COMPOSER_SHUFFLE'
    GENRE_SHUFFLE = 'GENRE_SHUFFLE'
    FORM_SHUFFLE = 'FORM_SHUFFLE'
    INSTRUMENT_SHUFFLE = 'INSTRUMENT_SHUFFLE'
    CATALOGUE_SHUFFLE = 'CATALOGUE_SHUFFLE'
    MAIN_ARTIST_SHUFFLE = 'MAIN_ARTIST_SHUFFLE'

    def is_grouping_type(self):
        return self not in [PlaylistSortType.RANDOM, PlaylistSortType.SEQUENCE]

    def getter_name_mapping(self):
        return {
            self.RANDOM: 'filepath',
            self.SEQUENCE: None,
            self.ALBUM_SHUFFLE: 'album',
            self.ARTIST_SHUFFLE: 'artist',
            self.COMPOSER_SHUFFLE: 'composer',
            self.GENRE_SHUFFLE: 'get_genre',
            self.FORM_SHUFFLE: 'get_form',
            self.INSTRUMENT_SHUFFLE: 'get_instrument',
            self.CATALOGUE_SHUFFLE: 'get_catalogue',
            self.MAIN_ARTIST_SHUFFLE: 'get_main_artist'
        }[self]

    def grouping_list_name_mapping(self):
        return {
            self.RANDOM: HistoryType.TRACKS,
            self.SEQUENCE: None,
            self.ALBUM_SHUFFLE: HistoryType.ALBUMS,
            self.ARTIST_SHUFFLE: HistoryType.ARTISTS,
            self.COMPOSER_SHUFFLE: HistoryType.COMPOSERS,
            self.GENRE_SHUFFLE: HistoryType.GENRES,
            self.FORM_SHUFFLE: HistoryType.FORMS,
            self.INSTRUMENT_SHUFFLE: HistoryType.INSTRUMENTS,
            self.CATALOGUE_SHUFFLE: HistoryType.CATALOGUES,
            self.MAIN_ARTIST_SHUFFLE: HistoryType.MAIN_ARTISTS
        }[self]

    def get_translation(self):
        types = [
            PlaylistSortType.RANDOM,
            PlaylistSortType.SEQUENCE,
            PlaylistSortType.ALBUM_SHUFFLE,
            PlaylistSortType.ARTIST_SHUFFLE,
            PlaylistSortType.COMPOSER_SHUFFLE,
            PlaylistSortType.GENRE_SHUFFLE,
            PlaylistSortType.FORM_SHUFFLE,
            PlaylistSortType.INSTRUMENT_SHUFFLE,
            PlaylistSortType.CATALOGUE_SHUFFLE,
            PlaylistSortType.MAIN_ARTIST_SHUFFLE
        ]
        return PlaylistSortType.get_translated_names()[types.index(self)]

    def get_grouping_readable_name(self):
        if self == PlaylistSortType.RANDOM or self == PlaylistSortType.SEQUENCE:
            return None
        if self == PlaylistSortType.ALBUM_SHUFFLE:
            return _("Album")
        if self == PlaylistSortType.ARTIST_SHUFFLE:
            return _("Artist")
        if self == PlaylistSortType.COMPOSER_SHUFFLE:
            return _("Composer")
        if self == PlaylistSortType.GENRE_SHUFFLE:
            return _("Genre")
        if self == PlaylistSortType.FORM_SHUFFLE:
            return _("Form")
        if self == PlaylistSortType.INSTRUMENT_SHUFFLE:
            return _("Instrument")
        if self == PlaylistSortType.CATALOGUE_SHUFFLE:
            return _("Catalogue")
        if self == PlaylistSortType.MAIN_ARTIST_SHUFFLE:
            return _("Main Artist")
        raise Exception(f"Unhandled sort type {self}")

    def get_scope_priority(self) -> int:
        """
        Returns the scope priority/size for sorting purposes.
        Higher numbers indicate larger scopes (more tracks typically match).
        Priority order: GENRE > COMPOSER > ARTIST > INSTRUMENT > FORM > CATALOGUE > ALBUM > RANDOM/SEQUENCE
        """
        priority_map = {
            PlaylistSortType.GENRE_SHUFFLE: 7,
            PlaylistSortType.COMPOSER_SHUFFLE: 6,
            PlaylistSortType.ARTIST_SHUFFLE: 5,
            # Same conceptual scope as ARTIST_SHUFFLE; it is not one of the fields
            # get_largest_scope_from_search_fields ranks, so the tie is never consulted.
            PlaylistSortType.MAIN_ARTIST_SHUFFLE: 5,
            PlaylistSortType.INSTRUMENT_SHUFFLE: 4,
            PlaylistSortType.FORM_SHUFFLE: 3,
            PlaylistSortType.CATALOGUE_SHUFFLE: 2,
            PlaylistSortType.ALBUM_SHUFFLE: 1,
            PlaylistSortType.RANDOM: 0,
            PlaylistSortType.SEQUENCE: 0,
        }
        return priority_map.get(self, 0)

    @staticmethod
    def get_largest_scope_from_search_fields(composer: str = "", artist: str = "", genre: str = "",
                                             instrument: str = "", form: str = "", album: str = "",
                                             catalogue: str = "") -> 'PlaylistSortType':
        """
        Determines the largest scope from the provided search fields.
        Returns the PlaylistSortType corresponding to the field with the largest scope.
        Uses get_scope_priority() to determine which field has the largest scope.
        """
        # Map search fields to their corresponding PlaylistSortType
        field_mappings = [
            (composer, PlaylistSortType.COMPOSER_SHUFFLE),
            (artist, PlaylistSortType.ARTIST_SHUFFLE),
            (genre, PlaylistSortType.GENRE_SHUFFLE),
            (instrument, PlaylistSortType.INSTRUMENT_SHUFFLE),
            (form, PlaylistSortType.FORM_SHUFFLE),
            (catalogue, PlaylistSortType.CATALOGUE_SHUFFLE),
            (album, PlaylistSortType.ALBUM_SHUFFLE),
        ]
        
        # Find the field with the highest priority among non-empty fields
        largest_scope = PlaylistSortType.RANDOM
        highest_priority = -1
        
        for field_value, sort_type in field_mappings:
            if field_value and field_value.strip():
                priority = sort_type.get_scope_priority()
                if priority > highest_priority:
                    highest_priority = priority
                    largest_scope = sort_type
        
        return largest_scope

    @staticmethod
    def get(name):
        if isinstance(name, PlaylistSortType):
            return name

        try:
            return PlaylistSortType[name]
        except (KeyError, ValueError):
            pass

        if not isinstance(name, str):
            logger.error(f"Unknown playlist sort type: {name} - Tried conversion from type: {type(name)}", exc_info=True)
            return PlaylistSortType.RANDOM

        for sort_type in PlaylistSortType:
            if sort_type.name.upper() == name.upper() or sort_type.get_translation() == name:
                return sort_type

        logger.error(f"Unknown playlist sort type: {name}", exc_info=True)
        return PlaylistSortType.RANDOM

    @staticmethod
    def get_translated_names():
        return [
            _('Random'),
            _('Sequence'),
            _('Album Shuffle'),
            _('Artist Shuffle'),
            _('Composer Shuffle'),
            _('Genre Shuffle'),
            _('Form Shuffle'),
            _('Instrument Shuffle'),
            _('Catalogue Shuffle'),
            _('Main Artist Shuffle'),
        ]

    @staticmethod
    def get_from_translation(translation):
        types = [
            PlaylistSortType.RANDOM,
            PlaylistSortType.SEQUENCE,
            PlaylistSortType.ALBUM_SHUFFLE,
            PlaylistSortType.ARTIST_SHUFFLE,
            PlaylistSortType.COMPOSER_SHUFFLE,
            PlaylistSortType.GENRE_SHUFFLE,
            PlaylistSortType.FORM_SHUFFLE,
            PlaylistSortType.INSTRUMENT_SHUFFLE,
            PlaylistSortType.CATALOGUE_SHUFFLE,
            PlaylistSortType.MAIN_ARTIST_SHUFFLE
        ]
        try:
            return types[PlaylistSortType.get_translated_names().index(translation)]
        except ValueError:
            return PlaylistSortType.RANDOM


class PlaybackMasterStrategy(Enum):
    ALL_MUSIC = "ALL_MUSIC"
    PLAYLIST_CONFIG = "PLAYLIST_CONFIG"

    @staticmethod
    def get(name):
        if isinstance(name, PlaybackMasterStrategy):
            return name
        
        try:
            return PlaybackMasterStrategy[name]
        except (KeyError, ValueError):
            pass
        
        if not isinstance(name, str):
            logger.error(f"Unknown playback master strategy: {name} - Tried conversion from type: {type(name)}", exc_info=True)
            return PlaybackMasterStrategy.ALL_MUSIC

        for strategy in PlaybackMasterStrategy:
            if strategy.name.upper() == name.upper() or strategy.get_translation() == name:
                return strategy

        logger.error(f"Unknown playback master strategy: {name}", exc_info=True)
        return PlaybackMasterStrategy.ALL_MUSIC

    def get_translation(self):
        strategies = [
            PlaybackMasterStrategy.ALL_MUSIC,
            PlaybackMasterStrategy.PLAYLIST_CONFIG,
        ]
        return PlaybackMasterStrategy.get_translated_names()[strategies.index(self)]

    @staticmethod
    def get_translated_names():
        return [
            _('All Music'),
            _('Playlist Config'),
        ]

    @staticmethod
    def get_from_translation(translation):
        strategies = [
            PlaybackMasterStrategy.ALL_MUSIC,
            PlaybackMasterStrategy.PLAYLIST_CONFIG,
        ]
        try:
            return strategies[PlaybackMasterStrategy.get_translated_names().index(translation)]
        except ValueError:
            return PlaybackMasterStrategy.ALL_MUSIC


class TrackAttribute(Enum):
    TITLE = "title"
    ALBUM = "album"
    ARTIST = "artist"
    COMPOSER = "composer"
    GENRE = "genre"
    FORM = "form"
    INSTRUMENT = "instrument"
    CATALOGUE = "catalogue"

    def get_translation(self):
        types = [
            TrackAttribute.TITLE,
            TrackAttribute.ALBUM,
            TrackAttribute.ARTIST,
            TrackAttribute.COMPOSER,
            TrackAttribute.GENRE,
            TrackAttribute.FORM,
            TrackAttribute.INSTRUMENT,
            TrackAttribute.CATALOGUE,
        ]
        return TrackAttribute.get_translated_names()[types.index(self)]

    @staticmethod
    def get_translated_names():
        return [
            _('Title'),
            _('Album'),
            _('Artist'),
            _('Composer'),
            _('Genre'),
            _('Form'),
            _('Instrument'),
            _('Catalogue'),
        ]

    @staticmethod
    def get_from_translation(translation):
        types = [
            TrackAttribute.TITLE,
            TrackAttribute.ALBUM,
            TrackAttribute.ARTIST,
            TrackAttribute.COMPOSER,
            TrackAttribute.GENRE,
            TrackAttribute.FORM,
            TrackAttribute.INSTRUMENT,
            TrackAttribute.CATALOGUE,
        ]
        try:
            return types[TrackAttribute.get_translated_names().index(translation)]
        except ValueError:
            return TrackAttribute.ARTIST

    def get_playlist_sort_type(self) -> PlaylistSortType:
        if self == TrackAttribute.COMPOSER:
            return PlaylistSortType.COMPOSER_SHUFFLE
        elif self == TrackAttribute.ARTIST:
            return PlaylistSortType.ARTIST_SHUFFLE
        elif self == TrackAttribute.GENRE:
            return PlaylistSortType.GENRE_SHUFFLE
        elif self == TrackAttribute.INSTRUMENT:
            return PlaylistSortType.INSTRUMENT_SHUFFLE
        elif self == TrackAttribute.FORM:
            return PlaylistSortType.FORM_SHUFFLE
        elif self == TrackAttribute.ALBUM:
            return PlaylistSortType.ALBUM_SHUFFLE
        elif self == TrackAttribute.CATALOGUE:
            return PlaylistSortType.CATALOGUE_SHUFFLE
        else:
            return PlaylistSortType.RANDOM


class ExtensionStrategy(Enum):
    COMPOSER = "extend by composer"
    ARTIST = "extend by artist"
    GENRE = "extend by genre"
    FORM = "extend by form"
    INSTRUMENT = "extend by instrument"
    RANDOM = "random"
    PROMPT = "extend by prompt"
    SPECIFIC_TAGS = "extend by specific tags"
    LINK_TYPE_A = "extend by link type a" # i.e. provide a link to a forum post with scrapable media content

    def get_translation(self):
        types = [
            ExtensionStrategy.COMPOSER,
            ExtensionStrategy.ARTIST,
            ExtensionStrategy.GENRE,
            ExtensionStrategy.FORM,
            ExtensionStrategy.INSTRUMENT,
            ExtensionStrategy.RANDOM,
            ExtensionStrategy.PROMPT,
            ExtensionStrategy.SPECIFIC_TAGS,
            ExtensionStrategy.LINK_TYPE_A,
        ]
        return ExtensionStrategy.get_translated_names()[types.index(self)]

    @staticmethod
    def get_translated_names():
        return [
            _('Composer'),
            _('Artist'),
            _('Genre'),
            _('Form'),
            _('Instrument'),
            _('Random'),
            'Prompt',
            'Specific tags',
            'Link type A',
        ]

    @staticmethod
    def get_from_translation(translation):
        types = [
            ExtensionStrategy.COMPOSER,
            ExtensionStrategy.ARTIST,
            ExtensionStrategy.GENRE,
            ExtensionStrategy.FORM,
            ExtensionStrategy.INSTRUMENT,
            ExtensionStrategy.RANDOM,
            ExtensionStrategy.PROMPT,
            ExtensionStrategy.SPECIFIC_TAGS,
            ExtensionStrategy.LINK_TYPE_A,
        ]
        try:
            return types[ExtensionStrategy.get_translated_names().index(translation)]
        except ValueError:
            return ExtensionStrategy.ARTIST


class Topic(Enum):
    WEATHER = "weather"
    NEWS = "news"
    HACKERNEWS = "hackernews"
    REDDIT = "reddit"
    BLUESKY = "bluesky"
    MASTODON = "mastodon"
    JOKE = "joke"
    FACT = "fact"
    FABLE = "fable"
    TRUTH_AND_LIE = "truth_and_lie"
    APHORISM = "aphorism"
    POEM = "poem"
    QUOTE = "quote"
    TONGUE_TWISTER = "tongue_twister"
    MOTIVATION = "motivation"
    CALENDAR = "calendar"
    TRACK_CONTEXT_PRIOR = "track_context_prior"
    TRACK_CONTEXT_POST = "track_context_post"
    PLAYLIST_CONTEXT = "playlist_context"
    RANDOM_WIKI_ARTICLE = "random_wiki_article"
    FUNNY_STORY = "funny_story"
    LANGUAGE_LEARNING = "language_learning"

    def translate(self):
        if self == Topic.WEATHER:
            return _("weather")
        elif self == Topic.NEWS:
            return _("news")
        elif self == Topic.HACKERNEWS:
            return "hacker news"
        elif self == Topic.REDDIT:
            return "Reddit"
        elif self == Topic.BLUESKY:
            return "Bluesky"
        elif self == Topic.MASTODON:
            return "Mastodon"
        elif self == Topic.JOKE:
            return _("joke")
        elif self == Topic.FACT:
            return _("fact")
        elif self == Topic.FABLE:
            return _("fable")
        elif self == Topic.TRUTH_AND_LIE:
            return _("truth and lie")
        elif self == Topic.APHORISM:
            return _("aphorism")
        elif self == Topic.POEM:
            return _("poem")
        elif self == Topic.QUOTE:
            return _("quote")
        elif self == Topic.TONGUE_TWISTER:
            return _("tongue twister")
        elif self == Topic.MOTIVATION:
            return _("motivation")
        elif self == Topic.CALENDAR:
            return _("calendar")
        elif self == Topic.TRACK_CONTEXT_PRIOR:
            return _("more about the next track")
        elif self == Topic.TRACK_CONTEXT_POST:
            return _("more about the last track")
        elif self == Topic.PLAYLIST_CONTEXT:
            return _("more about our playlist")
        elif self == Topic.RANDOM_WIKI_ARTICLE:
            return _("random wiki article")
        elif self == Topic.FUNNY_STORY:
            return _("funny story")
        elif self == Topic.LANGUAGE_LEARNING:
            return  _("language learning")
        else:
            raise Exception(f"unhandled topic: {self}")

    def get_prompt_topic_value(self):
        if self == Topic.HACKERNEWS:
            return "news"
        return str(self.value)

    def exempts_prompt_violations(self) -> bool:
        """Whether blacklist hits found in this topic's prompt may be exempted
        from the check on the LLM's output.

        The exemption keeps a prompt that names a blacklisted subject from
        looping until it raises. It is withheld for a social source, where the
        exempted region would be the fetched posts and a term arriving in one
        would become a term the DJ is allowed to say.
        """
        return self not in Topic.social_sources()

    @staticmethod
    def excluded_for_stream() -> list:
        """Topics that require local-library context and must not be used for live streams."""
        return [Topic.TRACK_CONTEXT_PRIOR, Topic.TRACK_CONTEXT_POST, Topic.PLAYLIST_CONTEXT]

    @staticmethod
    def current_events(excluding=None) -> list:
        """Topics that report on the outside world, optionally without one of them.

        Selection keeps them apart so the DJ does not run several of these
        segments in a row.
        """
        topics = [Topic.WEATHER, Topic.NEWS, Topic.HACKERNEWS] + Topic.social_sources()
        return [topic for topic in topics if topic is not excluding]

    @staticmethod
    def fetched_sources() -> list:
        """Current-events topics whose content comes from an external fetch, so
        a repeat inside the minimum window would re-read the same items."""
        return [Topic.NEWS, Topic.HACKERNEWS] + Topic.social_sources()

    @staticmethod
    def social_sources() -> list:
        """Topics whose payload is unedited text written by strangers, filtered
        by extensions/social_filter.py before it reaches a prompt."""
        return [Topic.REDDIT, Topic.BLUESKY, Topic.MASTODON]

    @staticmethod
    def from_value(value):
        """Convert various input types to a Topic enum value.
        
        Args:
            value: Can be a Topic enum, string, or None
            
        Returns:
            Topic: The corresponding Topic enum value, or None if conversion fails
            
        Examples:
            Topic.from_value("weather") -> Topic.WEATHER
            Topic.from_value(Topic.NEWS) -> Topic.NEWS
            Topic.from_value(None) -> None
        """
        if value is None:
            return None
        elif isinstance(value, Topic):
            return value
        elif isinstance(value, str):
            try:
                return Topic(value)
            except ValueError:
                return None
        else:
            return None

class HistoryType(Enum):
    TRACKS = "recently_played_filepaths"
    ALBUMS = "recently_played_albums"
    ARTISTS = "recently_played_artists"
    COMPOSERS = "recently_played_composers"
    GENRES = "recently_played_genres"
    FORMS = "recently_played_forms"
    INSTRUMENTS = "recently_played_instruments"
    CATALOGUES = "recently_played_catalogues"
    MAIN_ARTISTS = "recently_played_main_artists"

    def get_translation(self):
        types = [
            HistoryType.TRACKS,
            HistoryType.ALBUMS,
            HistoryType.ARTISTS,
            HistoryType.COMPOSERS,
            HistoryType.GENRES,
            HistoryType.FORMS,
            HistoryType.INSTRUMENTS,
            HistoryType.CATALOGUES,
            HistoryType.MAIN_ARTISTS,
        ]
        return HistoryType.get_translated_names()[types.index(self)]

    @staticmethod
    def get_translated_names():
        return [
            _('Tracks'),
            _('Albums'),
            _('Artists'),
            _('Composers'),
            _('Genres'),
            _('Forms'),
            _('Instruments'),
            _('Catalogues'),
            _('Main Artists'),
        ]

    @staticmethod
    def get_from_translation(translation):
        types = [
            HistoryType.TRACKS,
            HistoryType.ALBUMS,
            HistoryType.ARTISTS,
            HistoryType.COMPOSERS,
            HistoryType.GENRES,
            HistoryType.FORMS,
            HistoryType.INSTRUMENTS,
            HistoryType.CATALOGUES,
            HistoryType.MAIN_ARTISTS,
        ]
        try:
            return types[HistoryType.get_translated_names().index(translation)]
        except ValueError:
            return HistoryType.TRACKS

    def get_track_attribute(self) -> TrackAttribute:
        """Get the corresponding TrackAttribute for this history type."""
        return {
            HistoryType.TRACKS: TrackAttribute.TITLE,
            HistoryType.ALBUMS: TrackAttribute.ALBUM,
            HistoryType.ARTISTS: TrackAttribute.ARTIST,
            HistoryType.COMPOSERS: TrackAttribute.COMPOSER,
            HistoryType.GENRES: TrackAttribute.GENRE,
            HistoryType.FORMS: TrackAttribute.FORM,
            HistoryType.INSTRUMENTS: TrackAttribute.INSTRUMENT,
            HistoryType.CATALOGUES: TrackAttribute.CATALOGUE,
            # No dedicated TrackAttribute: favouriting and search stay on the raw
            # artist field, so a secondary credit remains findable.
            HistoryType.MAIN_ARTISTS: TrackAttribute.ARTIST
        }[self]


class BlacklistMode(Enum):
    REMOVE_WORD_OR_PHRASE = "REMOVE_WORD_OR_PHRASE"
    REMOVE_ENTIRE_TAG = "REMOVE_ENTIRE_TAG"
    FAIL_PROMPT = "FAIL_PROMPT"
    LOG_ONLY = "LOG_ONLY"

    def __str__(self):
        return self.value

    def display(self):
        # Use I18N._ for translation
        _ = I18N._
        display_map = {
            BlacklistMode.REMOVE_WORD_OR_PHRASE: _(u"Remove word/phrase (only the blacklisted part)"),
            BlacklistMode.REMOVE_ENTIRE_TAG: _(u"Remove entire tag (if any part matches)"),
            BlacklistMode.FAIL_PROMPT: _(u"Fail prompt (block generation)"),
            BlacklistMode.LOG_ONLY: _(u"Log only (do not remove, just log)"),
        }
        return display_map.get(self, str(self))

    @staticmethod
    def display_values():
        return [mode.display() for mode in BlacklistMode]

    @staticmethod
    def from_display(display_str):
        for mode in BlacklistMode:
            if mode.display() == display_str:
                return mode


class BlacklistItemType(Enum):
    # An item's own default scope: not tied to a particular identity type,
    # so it's checked in every typed query. What new items default to and
    # what legacy (pre-type) items are treated as on load.
    GENERAL = "general"
    # Query-only wildcard: a caller passes this to mean "no type
    # restriction, check every item" -- equivalent to omitting item_type.
    # Never a valid value for an item's own type (see assignable_types());
    # kept distinct from GENERAL so neither name has to carry both
    # meanings ("this item is unscoped" vs. "this query isn't scoping").
    ANY = "any"
    ARTIST = "artist"
    CHANNEL = "channel"

    def __str__(self):
        return self.value

    def display(self):
        _ = I18N._
        display_map = {
            BlacklistItemType.GENERAL: _(u"General"),
            BlacklistItemType.ANY: _(u"Any"),
            BlacklistItemType.ARTIST: _(u"Artist"),
            BlacklistItemType.CHANNEL: _(u"Channel"),
        }
        return display_map.get(self, str(self))

    @staticmethod
    def assignable_types():
        """Types a user can actually assign to an item. Excludes ANY, which only has meaning as a query filter."""
        return [BlacklistItemType.GENERAL, BlacklistItemType.ARTIST, BlacklistItemType.CHANNEL]

    @staticmethod
    def display_values():
        return [item_type.display() for item_type in BlacklistItemType.assignable_types()]

    @staticmethod
    def from_display(display_str):
        for item_type in BlacklistItemType.assignable_types():
            if item_type.display() == display_str:
                return item_type


class PersonaSex(Enum):
    """Enumeration of persona sex/gender options."""
    MALE = "M"
    FEMALE = "F"

    def get_translation(self):
        types = [
            PersonaSex.MALE,
            PersonaSex.FEMALE,
        ]
        return PersonaSex.get_translated_names()[types.index(self)]

    @staticmethod
    def get_translated_names():
        return [
            _('Male'),
            _('Female'),
        ]

    @staticmethod
    def get_from_translation(translation):
        types = [
            PersonaSex.MALE,
            PersonaSex.FEMALE,
        ]
        try:
            return types[PersonaSex.get_translated_names().index(translation)]
        except ValueError:
            return PersonaSex.MALE

    def get_legacy_value(self):
        """Get the legacy single character value used in the persona data."""
        return self.value

    @staticmethod
    def from_legacy_value(legacy_value):
        """Convert a legacy single character value to PersonaSex enum."""
        if not legacy_value:
            return PersonaSex.MALE
        
        legacy_upper = legacy_value.upper()
        if legacy_upper == "M":
            return PersonaSex.MALE
        elif legacy_upper in ("F", "W"):
            return PersonaSex.FEMALE
        else:
            return PersonaSex.MALE  # Default fallback

    @staticmethod
    def to_translated_display(legacy_value):
        """Convert a legacy single character value to translated display string."""
        return PersonaSex.from_legacy_value(legacy_value).get_translation()


class PersonaAddress(Enum):
    """How a persona addresses the listener in languages that have a formal
    and an informal form, such as Sie and du. The values are stored in the
    persona data."""
    FORMAL = "formal"
    INFORMAL = "informal"

    def get_translation(self):
        if self == PersonaAddress.FORMAL:
            return _("Formal")
        elif self == PersonaAddress.INFORMAL:
            return _("Informal")
        else:
            raise Exception(f"Unhandled persona address: {self}")


class IntroType(Enum):
    """Enumeration of introduction types for DJ personas."""
    INTRO = "intro"
    REINTRO = "reintro"
    NONE = None

    def get_translation(self):
        if self == IntroType.INTRO:
            return _("Introduction")
        elif self == IntroType.REINTRO:
            return _("Re-introduction")
        elif self == IntroType.NONE:
            return _("No introduction")
        else:
            raise Exception(f"Unhandled intro type: {self}")

    def get_template_name(self):
        """Get the template name for this intro type."""
        if self == IntroType.INTRO:
            return "persona_intro"
        elif self == IntroType.REINTRO:
            return "persona_reintro"
        elif self == IntroType.NONE:
            return None
        else:
            raise Exception(f"Unhandled intro type: {self}")

    @staticmethod
    def get_translated_names():
        return [
            _("Introduction"),
            _("Re-introduction"),
            _("No introduction"),
        ]

    @staticmethod
    def get_from_translation(translation):
        types = [
            IntroType.INTRO,
            IntroType.REINTRO,
            IntroType.NONE,
        ]
        try:
            return types[IntroType.get_translated_names().index(translation)]
        except ValueError:
            return IntroType.NONE


class ProtectedActions(Enum):
    """Enumeration of actions that can be password protected."""
    RUN_SEARCH = "run_search"
    VIEW_LIBRARY = "view_library"
    VIEW_HISTORY = "view_history"
    EDIT_LIBRARY_VOCABULARY = "edit_library_vocabulary"
    EDIT_PERSONAS = "edit_personas"
    EDIT_SCHEDULES = "edit_schedules"
    EDIT_EXTENSIONS = "edit_extensions"
    EDIT_PLAYLISTS = "edit_playlists"
    EDIT_FAVORITES = "edit_favorites"
    EDIT_BLACKLIST = "edit_blacklist"
    REVEAL_BLACKLIST_CONCEPTS = "reveal_blacklist_concepts"
    DELETE_MEDIA = "delete_media"
    EDIT_CONFIGURATION = "edit_configuration"
    START_APPLICATION = "start_application"
    ACCESS_ADMIN = "access_admin"
    
    @staticmethod
    def get_action(action_name: str):
        """Get the ProtectedActions enum value for a given action name."""
        try:
            return ProtectedActions(action_name.lower().replace(" ", "_"))
        except ValueError:
            return None

    def get_description(self):
        """Get the user-friendly description for this action."""
        descriptions = {
            ProtectedActions.RUN_SEARCH: _("Run Search"),
            ProtectedActions.VIEW_LIBRARY: _("View Library"),
            ProtectedActions.VIEW_HISTORY: _("View History"),
            ProtectedActions.EDIT_LIBRARY_VOCABULARY: _("Edit Library Vocabulary"),
            ProtectedActions.EDIT_PERSONAS: _("Edit Personas"),
            ProtectedActions.EDIT_SCHEDULES: _("Edit Schedules"),
            ProtectedActions.EDIT_EXTENSIONS: _("Edit Extensions"),
            ProtectedActions.EDIT_PLAYLISTS: _("Edit Playlists"),
            ProtectedActions.EDIT_FAVORITES: _("Edit Favorites"),
            ProtectedActions.EDIT_BLACKLIST: _("Edit Blacklist"),
            ProtectedActions.REVEAL_BLACKLIST_CONCEPTS: _("Reveal Blacklist Concepts"),
            ProtectedActions.DELETE_MEDIA: _("Delete Media"),
            ProtectedActions.EDIT_CONFIGURATION: _("Edit Configuration"),
            ProtectedActions.START_APPLICATION: _("Start Application"),
            ProtectedActions.ACCESS_ADMIN: _("Access Password Administration")
        }
        return descriptions.get(self, self.value)


class TrackResult(NamedTuple):
    """Result from next_track() / upcoming_track() calls.

    Backward-compatible with the previous ``(track, old_grouping, new_grouping)``
    tuple return, so existing destructuring continues to work unchanged.

    ``config_index`` and ``config_changed`` are populated by
    ``PlaybackConfigMaster`` to give downstream consumers visibility into
    multi-playlist interleaving boundaries.
    """
    track: Optional[Any] = None          # MediaTrack or None
    old_grouping: Optional[str] = None
    new_grouping: Optional[str] = None
    config_index: Optional[int] = None   # Index of the config that produced this track
    config_changed: bool = False         # True when config switched since the previous track
    group_position: Optional[int] = None  # 1-based position of track within its group
    group_total: Optional[int] = None     # Total tracks in the current group
    current_grouping: Optional[str] = None  # Group name for the current track

