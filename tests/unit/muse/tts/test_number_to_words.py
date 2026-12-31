import pytest

from lib.translations import I18N
from muse.tts.text_cleaner_ruleset import NumberToWordsConverter, TextCleanerRuleset


class TestNumberToWordsConverter:
    """Test class for NumberToWordsConverter functionality."""
    
    def test_single_digits(self):
        """Test conversion of single digits (0-9)."""
        assert NumberToWordsConverter.convert_number(0) == "zero"
        assert NumberToWordsConverter.convert_number(1) == "one"
        assert NumberToWordsConverter.convert_number(2) == "two"
        assert NumberToWordsConverter.convert_number(3) == "three"
        assert NumberToWordsConverter.convert_number(4) == "four"
        assert NumberToWordsConverter.convert_number(5) == "five"
        assert NumberToWordsConverter.convert_number(6) == "six"
        assert NumberToWordsConverter.convert_number(7) == "seven"
        assert NumberToWordsConverter.convert_number(8) == "eight"
        assert NumberToWordsConverter.convert_number(9) == "nine"
    
    def test_teens(self):
        """Test conversion of teen numbers (10-19)."""
        assert NumberToWordsConverter.convert_number(10) == "ten"
        assert NumberToWordsConverter.convert_number(11) == "eleven"
        assert NumberToWordsConverter.convert_number(12) == "twelve"
        assert NumberToWordsConverter.convert_number(13) == "thirteen"
        assert NumberToWordsConverter.convert_number(14) == "fourteen"
        assert NumberToWordsConverter.convert_number(15) == "fifteen"
        assert NumberToWordsConverter.convert_number(16) == "sixteen"
        assert NumberToWordsConverter.convert_number(17) == "seventeen"
        assert NumberToWordsConverter.convert_number(18) == "eighteen"
        assert NumberToWordsConverter.convert_number(19) == "nineteen"
    
    def test_tens(self):
        """Test conversion of tens (20, 30, 40, etc.)."""
        assert NumberToWordsConverter.convert_number(20) == "twenty"
        assert NumberToWordsConverter.convert_number(30) == "thirty"
        assert NumberToWordsConverter.convert_number(40) == "forty"
        assert NumberToWordsConverter.convert_number(50) == "fifty"
        assert NumberToWordsConverter.convert_number(60) == "sixty"
        assert NumberToWordsConverter.convert_number(70) == "seventy"
        assert NumberToWordsConverter.convert_number(80) == "eighty"
        assert NumberToWordsConverter.convert_number(90) == "ninety"
    
    def test_compound_numbers(self):
        """Test conversion of compound numbers (21, 45, etc.)."""
        assert NumberToWordsConverter.convert_number(21) == "twenty-one"
        assert NumberToWordsConverter.convert_number(32) == "thirty-two"
        assert NumberToWordsConverter.convert_number(45) == "forty-five"
        assert NumberToWordsConverter.convert_number(67) == "sixty-seven"
        assert NumberToWordsConverter.convert_number(89) == "eighty-nine"
        assert NumberToWordsConverter.convert_number(99) == "ninety-nine"
    
    def test_hundreds(self):
        """Test conversion of hundreds."""
        assert NumberToWordsConverter.convert_number(100) == "one hundred"
        assert NumberToWordsConverter.convert_number(200) == "two hundred"
        assert NumberToWordsConverter.convert_number(500) == "five hundred"
        assert NumberToWordsConverter.convert_number(101) == "one hundred and one"
        assert NumberToWordsConverter.convert_number(123) == "one hundred and twenty-three"
        assert NumberToWordsConverter.convert_number(234) == "two hundred and thirty-four"
        assert NumberToWordsConverter.convert_number(456) == "four hundred and fifty-six"
        assert NumberToWordsConverter.convert_number(789) == "seven hundred and eighty-nine"
        assert NumberToWordsConverter.convert_number(999) == "nine hundred and ninety-nine"
    
    def test_thousands(self):
        """Test conversion of thousands."""
        assert NumberToWordsConverter.convert_number(1000) == "one thousand"
        assert NumberToWordsConverter.convert_number(2000) == "two thousand"
        assert NumberToWordsConverter.convert_number(5000) == "five thousand"
        assert NumberToWordsConverter.convert_number(1001) == "one thousand one"
        assert NumberToWordsConverter.convert_number(1234) == "one thousand two hundred and thirty-four"
        assert NumberToWordsConverter.convert_number(5678) == "five thousand six hundred and seventy-eight"
        assert NumberToWordsConverter.convert_number(9999) == "nine thousand nine hundred and ninety-nine"
    
    def test_tens_of_thousands(self):
        """Test conversion of tens of thousands (round numbers)."""
        assert NumberToWordsConverter.convert_number(10000) == "ten thousand"
        assert NumberToWordsConverter.convert_number(20000) == "twenty thousand"
        assert NumberToWordsConverter.convert_number(50000) == "fifty thousand"
        assert NumberToWordsConverter.convert_number(100000) == "one hundred thousand"
        assert NumberToWordsConverter.convert_number(250000) == "two hundred and fifty thousand"
    
    def test_millions(self):
        """Test conversion of millions."""
        assert NumberToWordsConverter.convert_number(1000000) == "one million"
        assert NumberToWordsConverter.convert_number(2000000) == "two million"
        assert NumberToWordsConverter.convert_number(5000000) == "five million"
        assert NumberToWordsConverter.convert_number(1000001) == "one million one"
        assert NumberToWordsConverter.convert_number(1234567) == "one million two hundred and thirty-four thousand five hundred and sixty-seven"
        assert NumberToWordsConverter.convert_number(9999999) == "nine million nine hundred and ninety-nine thousand nine hundred and ninety-nine"
    
    def test_negative_numbers(self):
        """Test conversion of negative numbers."""
        assert NumberToWordsConverter.convert_number(-1) == "negative one"
        assert NumberToWordsConverter.convert_number(-10) == "negative ten"
        assert NumberToWordsConverter.convert_number(-21) == "negative twenty-one"
        assert NumberToWordsConverter.convert_number(-123) == "negative one hundred and twenty-three"
    
    def test_convert_text_numbers_single(self):
        """Test converting numbers in text (single numbers)."""
        assert NumberToWordsConverter.convert_text_numbers("I have 1 apple") == "I have one apple"
        assert NumberToWordsConverter.convert_text_numbers("There are 5 cats") == "There are five cats"
        assert NumberToWordsConverter.convert_text_numbers("The number is 10") == "The number is ten"
        assert NumberToWordsConverter.convert_text_numbers("I saw 21 birds") == "I saw twenty-one birds"
        assert NumberToWordsConverter.convert_text_numbers("Price: 100 dollars") == "Price: one hundred dollars"
        assert NumberToWordsConverter.convert_text_numbers("Year: 2024") == "Year: two thousand twenty-four"
    
    def test_convert_text_numbers_multiple(self):
        """Test converting multiple numbers in text."""
        result = NumberToWordsConverter.convert_text_numbers("I have 3 apples and 5 oranges")
        assert result == "I have three apples and five oranges"
        
        result = NumberToWordsConverter.convert_text_numbers("There were 10 people at 2 events")
        assert result == "There were ten people at two events"
        
        result = NumberToWordsConverter.convert_text_numbers("The temperature is 25 degrees and humidity is 60 percent")
        assert result == "The temperature is twenty-five degrees and humidity is sixty percent"
    
    def test_convert_text_numbers_with_word_boundaries(self):
        """Test that numbers are only converted when they are standalone words."""
        # Should not match numbers inside words
        result = NumberToWordsConverter.convert_text_numbers("test123test")
        assert result == "test123test"  # Should remain unchanged
        
        # Should match standalone numbers
        result = NumberToWordsConverter.convert_text_numbers("test 123 test")
        assert result == "test one hundred and twenty-three test"
    
    def test_convert_text_numbers_large_round_numbers(self):
        """Test that large round numbers are converted."""
        # Round numbers should be converted
        result = NumberToWordsConverter.convert_text_numbers("The population is 20000")
        assert "twenty thousand" in result
        assert "approximately" not in result.lower()
        
        result = NumberToWordsConverter.convert_text_numbers("The population is 100000")
        assert "one hundred thousand" in result
        assert "approximately" not in result.lower()
        
        result = NumberToWordsConverter.convert_text_numbers("The population is 2000000")
        assert "two million" in result
        assert "approximately" not in result.lower()
    
    def test_convert_text_numbers_specific_large_numbers(self):
        """Test that specific large numbers are rounded and marked as approximate."""
        # Specific numbers should be rounded and marked as approximate
        result = NumberToWordsConverter.convert_text_numbers("The population is 12345")
        assert "approximately" in result.lower()
        assert "twelve thousand" in result or "thirteen thousand" in result
        
        result = NumberToWordsConverter.convert_text_numbers("The population is 123456")
        assert "approximately" in result.lower()
        assert "thousand" in result or "hundred thousand" in result
        
        result = NumberToWordsConverter.convert_text_numbers("The population is 1234567")
        assert "approximately" in result.lower()
        assert "million" in result or "hundred thousand" in result
    
    def test_convert_text_numbers_very_large_numbers(self):
        """Test that numbers over 10 million remain as digits."""
        # Numbers over 10 million should remain as digits
        result = NumberToWordsConverter.convert_text_numbers("The population is 15000000")
        assert result == "The population is 15000000"
        
        result = NumberToWordsConverter.convert_text_numbers("The number is 12345678")
        assert result == "The number is 12345678"
    
    def test_convert_text_numbers_negative_in_text(self):
        """Test converting negative numbers in text."""
        result = NumberToWordsConverter.convert_text_numbers("The temperature is -5 degrees")
        assert result == "The temperature is negative five degrees"
        
        result = NumberToWordsConverter.convert_text_numbers("Balance: -100 dollars")
        assert result == "Balance: negative one hundred dollars"
        
        # Test negative large numbers with approximation
        result = NumberToWordsConverter.convert_text_numbers("The temperature is -12345 degrees")
        assert "negative" in result.lower()
        assert "approximately" in result.lower()
    
    def test_locale_registration(self):
        """Test locale-specific number word registration."""
        # Register a test locale
        NumberToWordsConverter.register_locale(
            "test",
            ones={0: "null", 1: "eins", 2: "zwei"},
            teens={10: "zehn", 11: "elf"},
            tens={20: "zwanzig"},
            hundred="hundert",
            thousand="tausend",
            million="millionen",
            and_word="und",
            approximately="ungefähr"
        )
        
        # Test that locale-specific words are used
        result = NumberToWordsConverter.convert_number(1, locale="test")
        assert result == "eins"
        
        result = NumberToWordsConverter.convert_number(10, locale="test")
        assert result == "zehn"
        
        result = NumberToWordsConverter.convert_number(100, locale="test")
        assert result == "eins hundert"
        
        result = NumberToWordsConverter.convert_number(1000000, locale="test")
        assert "millionen" in result
        
        # Test approximately
        result = NumberToWordsConverter.convert_number(12345, locale="test", add_approximately=True)
        assert "ungefähr" in result.lower()
        
        # Test that default locale still works
        result = NumberToWordsConverter.convert_number(1, locale=None)
        assert result == "one"
        
        # Clean up - remove test locale
        if "test" in NumberToWordsConverter._locale_overrides:
            del NumberToWordsConverter._locale_overrides["test"]
    
    def test_locale_fallback(self):
        """Test that missing locale falls back to default."""
        # Test with non-existent locale
        result = NumberToWordsConverter.convert_number(5, locale="nonexistent")
        assert result == "five"  # Should fall back to English
    
    def test_edge_cases(self):
        """Test edge cases and boundary conditions."""
        # Zero
        assert NumberToWordsConverter.convert_number(0) == "zero"
        
        # Round number at boundary (10000)
        result = NumberToWordsConverter.convert_text_numbers("The number is 10000")
        assert "ten thousand" in result
        
        # Empty text
        assert NumberToWordsConverter.convert_text_numbers("") == ""
        
        # Text with no numbers
        assert NumberToWordsConverter.convert_text_numbers("Hello world") == "Hello world"
        
        # Text with only numbers
        assert NumberToWordsConverter.convert_text_numbers("123") == "one hundred and twenty-three"
    
    def test_round_number_detection(self):
        """Test the _is_round_number method."""
        # Round numbers
        assert NumberToWordsConverter._is_round_number(10000) == True
        assert NumberToWordsConverter._is_round_number(20000) == True
        assert NumberToWordsConverter._is_round_number(100000) == True
        assert NumberToWordsConverter._is_round_number(2000000) == True
        
        # Specific numbers
        assert NumberToWordsConverter._is_round_number(12345) == False
        assert NumberToWordsConverter._is_round_number(123456) == False
        assert NumberToWordsConverter._is_round_number(1234567) == False
    
    def test_round_large_number(self):
        """Test the _round_large_number method."""
        # Round to nearest thousand
        assert NumberToWordsConverter._round_large_number(12345) == 12000
        assert NumberToWordsConverter._round_large_number(12500) == 13000
        assert NumberToWordsConverter._round_large_number(12499) == 12000
        
        # Round to nearest hundred thousand
        assert NumberToWordsConverter._round_large_number(1234567) == 1200000
        assert NumberToWordsConverter._round_large_number(1250000) == 1300000
        
        # Round to nearest million
        assert NumberToWordsConverter._round_large_number(12345678) == 12000000
        assert NumberToWordsConverter._round_large_number(12500000) == 13000000
        
        # Negative numbers
        assert NumberToWordsConverter._round_large_number(-12345) == -12000


class TestGermanCompoundNumbers:
    """German names the ones before the tens (21 is "einundzwanzig") and writes
    everything below a million as one word."""

    GERMAN = dict(
        ones={0: "null", 1: "eins", 2: "zwei", 3: "drei", 4: "vier", 5: "fünf",
              6: "sechs", 7: "sieben", 8: "acht", 9: "neun"},
        teens={10: "zehn", 11: "elf", 12: "zwölf", 13: "dreizehn", 14: "vierzehn",
               15: "fünfzehn", 16: "sechzehn", 17: "siebzehn", 18: "achtzehn", 19: "neunzehn"},
        tens={20: "zwanzig", 30: "dreißig", 40: "vierzig", 50: "fünfzig",
              60: "sechzig", 70: "siebzig", 80: "achtzig", 90: "neunzig"},
        hundred="hundert", thousand="tausend", million="millionen", and_word="und",
    )

    @pytest.fixture(autouse=True)
    def own_locales(self, monkeypatch):
        monkeypatch.setattr(NumberToWordsConverter, "_locale_overrides", {})

    @pytest.mark.parametrize("num, words", [
        (21, "einundzwanzig"),
        (42, "zweiundvierzig"),
        (99, "neunundneunzig"),
        (30, "dreißig"),
        (19, "neunzehn"),
        (1, "eins"),
        (100, "einhundert"),
        (101, "einhunderteins"),
        (105, "einhundertfünf"),
        (243, "zweihundertdreiundvierzig"),
        (1000, "eintausend"),
        (1234, "eintausendzweihundertvierunddreißig"),
        (21000, "einundzwanzigtausend"),
        (101000, "einhunderteintausend"),
        (2000000, "zwei millionen"),
        (1000000, "eine million"),
        (1500000, "eine million fünfhunderttausend"),
        (21000000, "einundzwanzig millionen"),
    ])
    def test_ones_come_before_the_tens(self, num, words):
        NumberToWordsConverter.register_locale("de", **self.GERMAN)
        assert NumberToWordsConverter.convert_number(num, locale="de") == words

    def test_a_regional_locale_uses_the_same_order(self):
        NumberToWordsConverter.register_locale("de_AT", **self.GERMAN)
        assert NumberToWordsConverter.convert_number(21, locale="de_AT") == "einundzwanzig"

    def test_the_order_can_be_switched_off(self):
        NumberToWordsConverter.register_locale("de", ones_before_tens=False, **self.GERMAN)
        assert NumberToWordsConverter.convert_number(21, locale="de") == "zwanzig-eins"

    @pytest.mark.parametrize("text, spoken", [
        ("1703", "siebzehnhundertdrei"),
        ("1990", "neunzehnhundertneunzig"),
        ("1100", "elfhundert"),
        ("1651", "sechzehnhunderteinundfünfzig"),
        ("2003", "zweitausenddrei"),
        ("1099", "eintausendneunundneunzig"),
        ("1651-1703", "sechzehnhunderteinundfünfzig bis siebzehnhundertdrei"),
    ])
    def test_years_are_read_in_hundreds(self, text, spoken):
        NumberToWordsConverter.register_locale("de", to="bis", **self.GERMAN)
        assert NumberToWordsConverter.convert_text_numbers(text, locale="de") == spoken

    def test_english_keeps_one_million(self):
        NumberToWordsConverter.register_locale("de", **self.GERMAN)
        assert NumberToWordsConverter.convert_number(1000000) == "one million"

    def test_joining_can_be_switched_off(self):
        NumberToWordsConverter.register_locale("de", joined_compounds=False, **self.GERMAN)
        assert NumberToWordsConverter.convert_number(243, locale="de") == \
            "zwei hundert und dreiundvierzig"

    def test_other_locales_keep_tens_first(self):
        NumberToWordsConverter.register_locale("de", **self.GERMAN)
        assert NumberToWordsConverter.convert_number(21) == "twenty-one"

    def test_config_driven_cleaning(self, monkeypatch):
        cleaner = TextCleanerRuleset()
        monkeypatch.setattr(cleaner, "_is_likely_english", lambda _text: False)
        assert "einundzwanzig" in cleaner.clean("Er ist 21 Jahre alt", locale="de")


class TestEnglishYears:
    """English reads 1100-1999 as two pairs of digits, as years are spoken."""

    @pytest.mark.parametrize("text, spoken", [
        ("1703", "seventeen oh three"),
        ("1990", "nineteen ninety"),
        ("1651", "sixteen fifty-one"),
        ("1700", "seventeen hundred"),
        ("1100", "eleven hundred"),
        ("2003", "two thousand three"),
        ("1099", "one thousand ninety-nine"),
        ("1651-1703", "sixteen fifty-one to seventeen oh three"),
    ])
    def test_years_are_read_in_pairs(self, text, spoken):
        assert NumberToWordsConverter.convert_text_numbers(text) == spoken

    def test_a_registered_english_locale_reads_years_in_pairs(self, monkeypatch):
        monkeypatch.setattr(NumberToWordsConverter, "_locale_overrides", {})
        NumberToWordsConverter.register_locale("en_GB")
        assert NumberToWordsConverter.convert_text_numbers("1703", locale="en_GB") == \
            "seventeen oh three"

    def test_other_registered_locales_keep_the_full_number(self, monkeypatch):
        monkeypatch.setattr(NumberToWordsConverter, "_locale_overrides", {})
        NumberToWordsConverter.register_locale("xx", hundred="hundred", thousand="thousand")
        assert NumberToWordsConverter.convert_text_numbers("1703", locale="xx") == \
            "one thousand seven hundred and three"


class TestTextCleanerRulesetIntegration:
    """Test integration of number conversion with TextCleanerRuleset."""

    def test_clean_skips_number_conversion_for_english(self):
        """English text keeps digits; the TTS model reads them without spelling out."""
        cleaner = TextCleanerRuleset()
        result = cleaner.clean("I have 5 apples", locale=None)
        assert "5" in result
        assert "five" not in result

    def test_clean_converts_numbers_when_not_detected_as_english(self, monkeypatch):
        """Digits are spelled out only when _is_likely_english returns False."""
        cleaner = TextCleanerRuleset()
        monkeypatch.setattr(cleaner, "_is_likely_english", lambda _text: False)
        result = cleaner.clean("I have 5 apples", locale=None)
        assert "five" in result
        assert "5" not in result

    def test_clean_preserves_other_cleaning_when_not_english(self, monkeypatch):
        """Number conversion runs alongside other cleaning rules for non-English paths."""
        cleaner = TextCleanerRuleset()
        monkeypatch.setattr(cleaner, "_is_likely_english", lambda _text: False)
        result = cleaner.clean("I have 3 apples and 2 oranges", locale=None)
        assert "three" in result
        assert "two" in result

    def test_clean_with_locale_when_not_english(self, monkeypatch):
        """Locale is passed through to number conversion when conversion runs."""
        cleaner = TextCleanerRuleset()
        monkeypatch.setattr(cleaner, "_is_likely_english", lambda _text: False)
        result = cleaner.clean("I have 5 apples", locale="en")
        assert "five" in result
        assert "5" not in result

    def test_clean_converts_numbers_to_german_from_config(self, monkeypatch):
        """German number_words from config_example (e.g. 5 -> fünf) apply when locale is de."""
        cleaner = TextCleanerRuleset()
        monkeypatch.setattr(cleaner, "_is_likely_english", lambda _text: False)
        result = cleaner.clean("Ich habe 5 Äpfel", locale="de")
        assert "fünf" in result
        assert "5" not in result

    def test_clean_replaces_hash_only_when_followed_by_number(self, monkeypatch):
        """# is spoken as 'number N' only when digits follow; bare # is left alone."""
        def spoken(number, locale):
            label = I18N.get_translation_override("Number \\1", locale)
            return label.replace("\\1", number).strip()

        assert spoken("5", "de") != spoken("5", "en")

        cleaner = TextCleanerRuleset()
        monkeypatch.setattr(cleaner, "_is_likely_english", lambda _text: True)

        numbered = cleaner.clean("Movement #5 in C major", locale="en")
        assert spoken("5", "en") in numbered
        assert "#5" not in numbered

        spaced = cleaner.clean("Movement # 12 in G major", locale="en")
        assert spoken("12", "en") in spaced
        assert "# 12" not in spaced

        bare_hash = cleaner.clean("C# minor is a key", locale="en")
        assert spoken("", "en") not in bare_hash
        assert "#" in bare_hash

        trailing_hash = cleaner.clean("See appendix # for details", locale="en")
        assert spoken("", "en") not in trailing_hash
        assert "#" in trailing_hash

        german_numbered = cleaner.clean("Satz #5 in C-Dur", locale="de")
        assert spoken("5", "de") in german_numbered
        assert "#5" not in german_numbered


if __name__ == "__main__":
    pytest.main([__file__])

