from dataclasses import dataclass
from enum import Enum
import re
from typing import Optional

from muse.tts.text_cleaner_ruleset import TextCleanerRuleset, primary_language
from muse.utils.config import config
from lib.logging_setup import get_logger
from lib.translations import I18N
from lib.utils import Utils

_ = I18N._
logger = get_logger(__name__)


class BracketLinePolicy(str, Enum):
    ALWAYS = "always"                    # drop any line starting with ( or [
    ANNOTATION_ONLY = "annotation_only"  # drop only a line that is entirely one bracketed span,
                                         # e.g. "[Chorus]", "(Applause)", "[Verse 1: X]"
    NEVER = "never"


class SplitStrategy(str, Enum):
    TOKENS = "tokens"        # cut every max_chunk_tokens - 1 whitespace tokens
    SENTENCES = "sentences"  # pack whole sentences up to the limit; token-split a single
                             # sentence longer than the limit


@dataclass
class ChunkingOptions:
    bracket_lines: BracketLinePolicy = BracketLinePolicy.ALWAYS
    join_wrapped_lines: bool = False     # join the lines of a paragraph with one space
    dehyphenate: bool = False            # "Voll-\nmond" -> "Vollmond"; needs join_wrapped_lines
    split_strategy: SplitStrategy = SplitStrategy.TOKENS
    max_chunk_tokens: Optional[int] = None   # None -> config.max_chunk_tokens
    record_dropped: bool = True          # keep (line_no, text) of dropped lines in Chunker.dropped_lines

    @classmethod
    def for_documents(cls) -> "ChunkingOptions":
        """Preset for reading prose files (books, articles)."""
        return cls(
            bracket_lines=BracketLinePolicy.ANNOTATION_ONLY,
            join_wrapped_lines=True,
            dehyphenate=True,
            split_strategy=SplitStrategy.SENTENCES,
        )


ANNOTATION_LINE = re.compile(r"^\s*(\[[^\]]*\]|\([^)]*\))\s*$")
# A sentence end must be followed by an optionally quoted/bracketed capital or digit, so
# abbreviations followed by lowercase or "(=" ("u. s. w. (= und so weiter)") don't split.
SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+(?=[\"'(\[]?[A-ZÄÖÜ0-9])")
# Words after which a trailing hyphen is an elision ("Nord- und Südamerika"), not a line break.
HYPHEN_KEEP_NEXT = {"de": {"und", "oder", "bis", "sowie"}, "en": {"and", "or", "to"}}


class Chunker:
    """
    Handles text chunking for TTS processing.
    """
    MAX_CHUNK_TOKENS = config.max_chunk_tokens
    cleaner = TextCleanerRuleset()
    
    # Redundancy thresholds and limits
    MIN_SIMILARITY_LENGTH = 20  # Minimum length to trust similarity checking
    # Ascending by threshold: the first tier the chunk length falls under applies.
    REDUNDANCY_TIERS = [
        (50, 3),    # Chunks under 50 chars can be repeated three times
        (100, 2),   # Chunks under 100 chars can be repeated twice
        (300, 1),   # Chunks under 300 chars can be repeated once
    ]

    def __init__(self, skip_cjk=True, skip_redundant=True, options=None, extra_rules=()):
        """
        Initialize a new Chunker instance.
        
        Args:
            skip_cjk: If True, handle CJK characters (Chinese, Japanese, Korean)
                     by replacing them with descriptive messages as they are not
                     well-handled by the TTS model.
            skip_redundant: If True, skip chunks that are highly similar to previously
                          seen chunks to avoid redundant output.
            options: ChunkingOptions; defaults to ChunkingOptions().
            extra_rules: TextModifierRules applied before the global ruleset, for this
                         chunker only. The shared class-level cleaner is never modified.
        """
        self.skip_cjk = skip_cjk
        self.skip_redundant = skip_redundant
        self.options = options or ChunkingOptions()
        self.extra_rules = list(extra_rules)
        self.max_chunk_tokens = self.options.max_chunk_tokens or self.MAX_CHUNK_TOKENS
        self.dropped_lines = []      # (line_no, text) of lines dropped by the bracket policy
        self.split_chunks = []       # indexes of paragraph chunks split for length
        self.skipped_redundant = 0   # chunks removed by skip_redundant
        self._cjk_warning_given = False
        self._cjk_scripts_seen = set()
        self._total_chars = 0
        self._cjk_chars = 0
        self._seen_chunks = []  # Store previously seen chunks for similarity comparison
        self._redundant_counts = {}  # Track how many times each chunk has been seen

    def _clean_xml(self, text):
        # Remove XML/HTML tags
        cleaned = re.sub(r'<[^>]+>', '', text)
        # Remove any remaining angle brackets
        cleaned = re.sub(r'[<>]', '', cleaned)
        return cleaned.strip()

    def _is_entirely_xml(self, text):
        # Check if text is entirely wrapped in XML/HTML tags
        return bool(re.match(r'^\s*<[^>]+>.*</[^>]+>\s*$', text))

    def _get_redundancy_limit(self, chunk_length):
        """
        Get the maximum number of times a chunk of given length can be repeated.
        
        Args:
            chunk_length: Length of the chunk in characters
            
        Returns:
            int: Maximum number of allowed repetitions
        """
        for threshold, limit in self.REDUNDANCY_TIERS:
            if chunk_length < threshold:
                return limit
        return 0  # No redundancy allowed for chunks above the highest threshold

    def _is_redundant(self, chunk):
        """
        Check if a chunk is redundant by comparing it with previously seen chunks.
        Uses a tiered system based on chunk length to determine allowed repetitions.
        
        Args:
            chunk: The chunk to check for redundancy
            
        Returns:
            bool: True if the chunk is redundant, False otherwise
        """
        if not self.skip_redundant:
            return False
            
        chunk_length = len(chunk)
        
        # Don't trust similarity checking for very short chunks
        if chunk_length < self.MIN_SIMILARITY_LENGTH:
            return False
            
        for seen_chunk in self._seen_chunks:
            if Utils.is_similar_strings(chunk, seen_chunk):
                # Get the redundancy limit for this chunk length
                redundancy_limit = self._get_redundancy_limit(chunk_length)
                
                # Count how many times this chunk has been seen
                current_count = self._redundant_counts.get(chunk, 0)
                
                if current_count < redundancy_limit:
                    # Allow this repetition
                    self._redundant_counts[chunk] = current_count + 1
                    return False
                return True
        return False

    def _clean(self, text, locale=None):
        """
        Clean and validate text chunks.
        
        Args:
            text: The text to clean
            locale: Optional locale for text cleaning
        
        Returns:
            str: Cleaned text, or None if the text should be skipped
        """
        # First clean XML/HTML
        cleaned = self._clean_xml(text)
        # Skip if entirely XML/HTML
        if self._is_entirely_xml(text) and not self.contains_alphanumeric(cleaned):
            return None
            
        # Handle CJK characters
        if self.skip_cjk:
            # Update character counts
            self._total_chars += len(cleaned)
            cjk_chars, script_counts = Utils.count_cjk_characters(cleaned)
            self._cjk_chars += cjk_chars
            
            # Check for CJK scripts
            if cjk_chars > 0:
                if script_counts['chinese'] > 0:
                    self._cjk_scripts_seen.add("Chinese")
                if script_counts['japanese'] > 0:
                    self._cjk_scripts_seen.add("Japanese")
                if script_counts['korean'] > 0:
                    self._cjk_scripts_seen.add("Korean")
            
            # Only warn if CJK is more than 4% of total and at least 5 CJK chars seen
            cjk_ratio = (self._cjk_chars / self._total_chars) if self._total_chars > 0 else 0
            if (not self._cjk_warning_given and self._cjk_scripts_seen and
                self._cjk_chars >= 5 and cjk_ratio > 0.04):
                scripts = [_("Chinese") if "Chinese" in self._cjk_scripts_seen else None,
                          _("Japanese") if "Japanese" in self._cjk_scripts_seen else None,
                          _("Korean") if "Korean" in self._cjk_scripts_seen else None]
                scripts = [s for s in scripts if s is not None]
                script_desc = _(" and ").join(scripts)
                warning = _("*This text contains {0}, I can't read it but it looks interesting*").format(script_desc)
                cleaned = warning + "\n\n" + cleaned
                self._cjk_warning_given = True
            
        # Apply normal cleaning
        cleaned = self.cleaner.clean(cleaned, locale, extra_rules=self.extra_rules)
        if (self.count_tokens(cleaned) > self.max_chunk_tokens
                and cleaned.startswith("\"") and cleaned.endswith("\"")):
            # The sentence segmentation algorithm does not break on quotes even if they are long.
            cleaned = cleaned[1:-1]
            
        # Check for redundancy
        if cleaned and self._is_redundant(cleaned):
            self.skipped_redundant += 1
            return None
            
        # Add to seen chunks if not redundant
        if cleaned:
            self._seen_chunks.append(cleaned)
            
        return cleaned

    @staticmethod
    def contains_alphanumeric(text):
        return bool(re.search(r'\w', text))

    def _should_drop(self, line):
        policy = self.options.bracket_lines
        if policy == BracketLinePolicy.NEVER:
            return False
        if policy == BracketLinePolicy.ANNOTATION_ONLY:
            return bool(ANNOTATION_LINE.match(line))
        return line.startswith("[") or line.startswith("(")

    @staticmethod
    def _is_soft_hyphen_break(chunk, nxt, locale):
        if not re.search(r"\w-$", chunk) or not nxt[:1].islower():
            return False
        first = re.match(r"\w+", nxt)
        keep = HYPHEN_KEEP_NEXT.get(primary_language(locale) or "en", set())
        return not (first and first.group(0) in keep)

    def _append_line(self, chunk, line, is_str, locale):
        if self.options.join_wrapped_lines:
            part = line.strip()
            if not chunk:
                return part
            if self.options.dehyphenate and self._is_soft_hyphen_break(chunk, part, locale):
                return chunk[:-1] + part
            return chunk + " " + part
        if is_str and len(chunk) > 0 and chunk[-1] != " ":
            chunk += " "
        return chunk + line

    def _yield_chunks(self, lines_iterable, is_str=False, split_on_each_line=False, locale=None):
        chunk = ""
        dropped_count = 0
        for line_no, line in enumerate(lines_iterable, start=1):
            if split_on_each_line:
                if self.contains_alphanumeric(line):
                    cleaned = self._clean(line.strip(), locale)
                    if cleaned is not None:
                        yield cleaned
                continue
            if line.strip() == "":
                if chunk.strip() != "":
                    if self.contains_alphanumeric(chunk):
                        cleaned = self._clean(chunk.strip(), locale)
                        if cleaned is not None:
                            yield cleaned
                chunk = ""
                continue
            if self._should_drop(line):
                dropped_count += 1
                if self.options.record_dropped:
                    self.dropped_lines.append((line_no, line.rstrip()))
                continue
            chunk = self._append_line(chunk, line, is_str, locale)
        if dropped_count and self.options.record_dropped:
            logger.info(_("Skipped {0} bracketed lines").format(dropped_count))
        if chunk.strip() != "":
            if self.contains_alphanumeric(chunk):
                cleaned = self._clean(chunk.strip(), locale)
                if cleaned is not None:
                    yield cleaned

    @staticmethod
    def count_tokens(chunk):
        return len(chunk.split())

    @staticmethod
    def split_tokens(chunk, size):
        chunk_tokens = chunk.split()
        return [" ".join(chunk_tokens[i: i + size]) for i in range(0, len(chunk_tokens), size)]

    def _split_sentences(self, chunk, limit):
        buf, n = [], 0
        for sentence in SENTENCE_END.split(chunk):
            k = self.count_tokens(sentence)
            if k > limit:
                if buf:
                    yield " ".join(buf)
                    buf, n = [], 0
                yield from self.split_tokens(sentence, size=limit)
                continue
            if n + k > limit and buf:
                yield " ".join(buf)
                buf, n = [], 0
            buf.append(sentence)
            n += k
        if buf:
            yield " ".join(buf)

    def yield_chunks(self, lines_iterable, is_str=False, split_on_each_line=False, locale=None):
        """
        Yield cleaned text chunks from the input.
        
        Args:
            lines_iterable: Iterable of text lines
            is_str: Whether the input is a string (True) or file (False)
            split_on_each_line: Whether to split on each line
            locale: Optional locale for text cleaning
        """
        chunks = self._yield_chunks(lines_iterable, is_str=is_str, split_on_each_line=split_on_each_line, locale=locale)
        for index, chunk in enumerate(chunks):
            if self.count_tokens(chunk) > self.max_chunk_tokens:
                self.split_chunks.append(index)
                limit = self.max_chunk_tokens - 1
                if self.options.split_strategy == SplitStrategy.SENTENCES:
                    yield from self._split_sentences(chunk, limit)
                else:
                    yield from self.split_tokens(chunk, size=limit)
            else:
                yield chunk

    def get_chunks(self, filepath, split_on_each_line=False, locale=None):
        """
        Get chunks from a file.
        
        Args:
            filepath: Path to the file to read
            split_on_each_line: Whether to split on each line
            locale: Optional locale for text cleaning
        """
        with open(filepath, 'r', encoding="utf8") as f:
            yield from self.yield_chunks(f, split_on_each_line=split_on_each_line, locale=locale)

    def get_str_chunks(self, text, split_on_each_line=False, locale=None):
        """
        Get chunks from a string.
        
        Args:
            text: The text to process
            split_on_each_line: Whether to split on each line
            locale: Optional locale for text cleaning
        """
        yield from self.yield_chunks(text.split("\n"), is_str=True, split_on_each_line=split_on_each_line, locale=locale)
