"""Fixes the words Kokoro says wrong before it speaks them.

Kokoro turns text into sounds with espeak, which knows one way to say each word. English has words
spelled the same and said two ways (heteronyms), and espeak picks the same one every time: "made of
lead" comes out as "leed", "she read it yesterday" as "reed", "he dove in" as "duv" (checked on the
PC, 2026-11-25). The cloud voice (Edge) guesses by context for some words and never for others: it says
every "bow" like "bough", every "wound" like the injury and every "row" like "roe" (measured
2026-12-26), so it gets the same decisions through fix_edge, in spellings it was heard to obey.

How: look at the words around each one and, when the other reading is meant, swap in a spelling
espeak says correctly ("led", "red", "dohv"). Novels are mostly past tense, so "read" after a
subject is past unless something says otherwise.

Also reads <data>/pronunciations.json if it exists: {"Koromi": "Ko roh mee"} - whole-word, case
insensitive, for names and words the rules do not cover. Edits are picked up without a restart.
"""
import json
import os
import re

try:
    from tools import textexpand, speechclean
except ImportError:    # run from inside tools/ (the PC server does)
    import textexpand
    import speechclean

VERSION = "p9"  # part of the audio cache key: bump when a rule changes so old audio is redone

MODALS = {"to", "will", "would", "can", "could", "should", "must", "may", "might", "shall", "do",
          "does", "did", "don't", "didn't", "doesn't", "can't", "cannot", "won't", "wouldn't",
          "couldn't", "shouldn't", "let's", "please", "i'll", "you'll", "we'll", "they'll",
          "he'll", "she'll", "it'll", "'ll", "gonna", "wanna", "never", "always"}
DETS = {"the", "a", "an", "his", "her", "my", "your", "their", "our", "its", "this", "that",
        "these", "those", "some", "no", "every", "each", "any"}
OBJ_START = DETS | {"it", "them", "him", "me", "us", "up", "down", "off", "in", "out", "back",
                    "around", "round", "through", "tight", "tightly", "eyes", "everything"}
SUBJECTS = {"i", "he", "she", "it", "we", "they", "you", "who", "one", "everyone", "nobody"}

METAL_NEXT = {"pipe", "pipes", "poisoning", "paint", "weight", "weights", "bullet", "bullets",
              "ball", "balls", "shot", "lined", "crystal", "apron", "sinker", "sinkers", "mine",
              "ore", "soldier", "soldiers", "slug", "slugs", "sheet", "sheets", "roof", "plate", "shielding", "shield"}
METAL_PREV = {"of", "molten", "solid", "pure", "melted", "with", "like", "heavy", "cold", "grey",
              "gray", "dull", "red", "white"}
NOT_METAL_NEXT = DETS | {"to", "them", "him", "her", "us", "me", "you", "the", "way", "role",
                         "singer", "character", "story", "in", "on", "from"}


HABITUAL_RE = re.compile(r"\b(every|each|always|often|usually|daily|sometimes|never|rarely|nightly)\b", re.I)
MINUTE_NEXT = {"detail", "details", "particle", "particles", "amount", "amounts", "traces", "trace",
               "fraction", "differences", "difference", "changes", "quantity", "quantities",
               "hint", "hints", "cracks", "crack", "movements", "movement", "adjustments", "flaws"}
BASS_FISH_NEXT = {"fish", "fishing", "fillet", "fillets", "lake", "boat"}
BASS_FISH_PREV = {"sea", "striped", "largemouth", "smallmouth", "caught", "catch", "catching", "grilled"}


def _cap(src, word):
    if src.isupper() and len(src) > 1:
        return word.upper()
    return word[0].upper() + word[1:] if src[0].isupper() else word


# For engines that take explicit sounds (VoiceStudio OmniVoice reads CMU phonemes in brackets) the same
# decisions can be written as exact sounds. Kept for reference: Rocco heard sound-coded clips on
# 2026-11-28 and read/read and bass/bass were still wrong, so Studio gets respellings instead (STUDIO).
CMU = {"led": "[L EH1 D]", "red": "[R EH1 D]", "cloze": "[K L OW1 Z]", "wownd": "[W AW1 N D]",
       "wynd": "[W AY1 N D]", "dohv": "[D OW1 V]", "bough": "[B AW1]", "mynute": "[M AY0 N UW1 T]",
       "bas": "[B AE1 S]"}

# Studio (OmniVoice) is a neural voice that guesses each homograph on its own and often guesses wrong
# both ways. So for Studio every reading is written out, the usual one too, in a spelling with only
# one way to say it. Key = the decision made by the rules below (None = the usual reading).
STUDIO = {
    ("lead", "led"): "led", ("lead", None): "leed",
    ("read", "red"): "red", ("read", None): "reed",
    ("minute", "mynute"): "my-noot",
    ("wind", "wynd"): "wined",
    ("bass", "bas"): "bass", ("bass", None): "base",  # fish keeps its own spelling once "base" is the instrument
    ("close", "cloze"): "cloze", ("wound", "wownd"): "wownd", ("dove", "dohv"): "dohv",
    ("bow", "bough"): "bough",
}

# espeak says "wynd" like the weather, so the turning kind of wind needs another spelling (checked
# 2026-12-21). Any decision not listed is spoken as written.
KOKORO = {"wynd": "wined", "wynds": "wines"}

# The second sense of a few more words, all spellings checked against Kokoro's own phonemes.
TEAR_IN = re.compile(r"^(?:fabric|cloth|shirt|robe|dress|sleeve|canvas|paper|page|reality|space|veil|wall|"
                     r"tent|sail|seam|armou?r)$")
BOWERS = {"disciples", "servants", "soldiers", "guards", "knights", "maids", "people", "crowd", "elders",
          "they", "all", "we", "i", "everyone", "he", "she"}
PATHS = {"path", "road", "river", "trail", "stream", "stair", "stairs", "staircase", "corridor", "track",
         "street", "tunnel"}

# Cloud voice (Edge) spellings, one for each reading we are sure of. Every one was checked against words
# that surely rhyme (2026-12-26): "wowned" and an accented "résumé" are said WRONG by it, so do not use them.
EDGE = {"beau": "beau", "bough": "bough", "wownd": "wownd", "wooned": "wooned", "rao": "rau", "rezumay": "rezumay",
        "led": "led", "leed": "leed", "red": "red", "reed": "reed", "wynd": "wined", "wynds": "wines", "tair": "tare",
        "tairs": "tares", "teer": "tier", "lyve": "lyve", "liv": "liv", "cloze": "cloze"}

SELVES = {"itself", "himself", "herself", "themselves", "myself", "yourself", "ourselves"}
WAYS = {"through", "between", "along", "across", "past", "toward", "towards", "into", "over", "from", "upward", "upwards",
        "downward", "downwards", "up", "down", "around", "round", "beneath", "under", "behind", "deeper", "away", "beside"}
PERFECT = {"had", "has", "have", "having", "i've", "you've", "we've", "they've", "hadn't", "haven't", "hasn't"}
AUX = {"do", "does", "did", "don't", "doesn't", "didn't", "can", "can't", "could", "couldn't", "will", "won't", "would",
       "wouldn't", "should", "shouldn't", "shall", "may", "might", "must"}
HELPERS = {"let", "lets", "letting", "make", "made", "makes", "making", "saw", "see", "watched", "watch", "watching",
           "heard", "hear", "help", "helped", "helping", "had", "have", "bid", "bade"}
THIRD = {"he", "she", "it", "who", "everyone", "nobody", "someone", "somebody", "everybody"}
TIME_WORDS = {"morning", "day", "night", "evening", "week", "month", "year", "time", "sunday", "monday", "weekend", "hour"}
PAST_TIMES = {"yesterday", "ago", "once", "earlier", "already", "last", "before", "somewhere"}
GOOD_READ = {"good", "quick", "long", "great", "nice", "fun", "easy", "short", "interesting", "must", "worthwhile", "solid",
             "fascinating", "light", "heavy", "first", "second", "final", "better", "best", "a", "an"}

WEAPON = {"arrow", "arrows", "quiver", "archer", "archers", "archery", "string", "bowstring", "shoot", "shot", "shooting",
          "hunt", "hunting", "hunter", "weapon", "weapons", "sword", "swords", "spear", "spears", "crossbow", "nocked", "dagger",
          "ribbon", "ribbons", "hair", "gift", "wrapped", "tied", "tie", "violin", "cello", "aim", "aimed"}
BOW_ADJ = {"deep", "low", "slight", "small", "polite", "respectful", "formal", "elegant", "graceful", "curt", "courteous",
           "little", "stiff", "sweeping", "theatrical", "mocking", "perfect", "short", "quick", "exaggerated", "final",
           "awkward", "half", "another", "shallow", "proper", "solemn", "humble", "hasty", "exaggerated", "gentlemanly",
           "flourishing", "brief", "simple", "slow", "ninety", "degree", "courtly", "traditional", "martial", "japanese"}
BOW_GIVERS = {"take", "took", "taking", "takes", "taken", "give", "gave", "giving", "gives", "given", "make", "made", "making",
              "makes", "offer", "offered", "offering", "offers", "with", "returned", "returning", "into", "in", "sketched",
              "performed", "executed", "swept", "dipped", "bent", "managed", "attempted", "dropped"}
BOW_NEXT = {"", "to", "before", "down", "when", "whenever", "as", "in", "at", "and", "low", "with", "their", "his", "her",
            "only", "deeply", "slightly", "respectfully", "politely", "out", "my", "your", "our", "again", "once"}
BOW_MANNER = {"low", "deeply", "slightly", "respectfully", "politely"}

QUARREL_ADJ = {"terrible", "blazing", "huge", "awful", "fierce", "furious", "loud", "heated", "bitter", "violent", "nasty",
               "screaming", "shouting", "massive", "family", "domestic", "drunken", "almighty", "flaming", "blistering", "noisy",
               "ugly", "petty", "horrible", "dreadful", "stupid", "angry", "silly", "public"}
QUARREL_NEXT = {"with", "about", "over", "between", "broke", "erupted", "outside", "through", "started", "last"}
QUARREL_VERB = {"had", "have", "having", "has", "heard", "hear", "started", "starting", "start", "after", "into", "overheard"}

SEATS = {"seats", "seat", "front", "back", "trees", "desks", "table", "tables", "houses", "chairs", "boat", "oars", "sat",
         "sitting", "theater", "theatre", "cinema", "column", "shelves", "behind", "ahead", "aisle"}

LYVE_NOUN = {"music", "wire", "wires", "ammunition", "ammo", "round", "rounds", "grenade", "grenades", "broadcast",
             "broadcasts", "stream", "streams", "streaming", "show", "shows", "performance", "performances", "audience", "bait",
             "fish", "animal", "animals", "chicken", "chickens", "mice", "mouse", "rat", "rats", "band", "concert", "concerts",
             "bullet", "bullets", "bomb", "bombs", "feed", "feeds", "coverage", "stage", "tv", "television", "recording",
             "event", "events", "specimen", "specimens", "chat", "streamer", "coals", "coal", "prey", "target", "targets",
             "footage", "video", "combat", "fire", "steel", "current", "cattle", "pigs", "insects", "subject", "subjects"}
AIRED = {"broadcast", "broadcasted", "streamed", "streaming", "aired", "airing", "shown", "performed", "performing", "recorded",
         "appearing", "appeared", "televised", "reporting", "go", "goes", "going", "went", "gone", "sang", "playing", "played"}
WOUND_ADJ = {"deep", "fatal", "open", "gaping", "old", "stab", "bullet", "knife", "head", "flesh", "fresh", "mortal", "chest",
             "gunshot", "shallow", "sword", "arm", "shoulder", "leg", "nasty", "small", "large", "festering", "bleeding",
             "infected", "severe", "serious", "minor", "ugly", "terrible", "previous", "first", "entry", "exit", "side", "stomach",
             "back", "neck", "spear", "arrow", "burn", "puncture", "bloody", "grievous", "single", "new", "wide", "abdominal",
             "of", "bite", "claw"}
METALS = {"silver", "iron", "copper", "steel", "gold", "tin", "zinc", "bronze", "mercury", "stone", "brass", "glass"}
WINDERS = {"snake", "serpent", "rope", "vine", "vines", "cord", "chain", "chains", "thread", "string", "tentacle", "tentacles",
           "ribbon", "line", "procession", "tail"}
PATHS_ALL = PATHS | {p + "s" for p in PATHS} | {"alley", "alleys", "passage", "passages", "steps", "highway", "way", "pathway",
                                              "pathways", "canyon", "valley", "roots", "route", "caravan"}


SEERS = {"let", "lets", "letting", "make", "made", "makes", "making", "saw", "see", "seen", "watched", "watch", "watching",
         "help", "helped", "helping", "helps", "heard", "hear"}
LEAD_STUFF = {"lined", "made", "full", "coated", "filled", "sealed", "piece", "weighted", "chunk", "ball", "bar", "box",
              "lump", "block", "covered", "plated", "sheet", "pound", "pounds", "ton", "tons", "pipes", "bars", "cast"}


def _seen_doing(low, n):
    """"helped her wind", "watched the butler bow": after such a verb and one person comes a plain verb."""
    prev = low[n - 1] if n else ""
    if prev in {"him", "her", "me", "us", "them", "you", "it"}:
        return n > 1 and low[n - 2] in SEERS
    return n > 2 and low[n - 2] in DETS and low[n - 3] in SEERS


def _plural(w):
    return w.endswith("s") and not w.endswith(("ss", "'s", "us", "is")) and len(w) > 3


def _bow(prev, prev2, nxt, low, n, after):
    if _seen_doing(low, n) and nxt in BOW_MANNER | {"so", "to", "before", "down", "his", "her", "their"}:
        return "bough"
    around = set(low)
    if nxt == "of" and {"ship", "boat", "vessel", "yacht", "canoe"} & set(after[1:4]):
        return "bough"
    if (nxt == "and" and after[1:2] and after[1] in {"arrow", "arrows", "quiver"}) or nxt in {"tie", "ties", "string", "arm"}:
        return "beau"
    armed = bool(around & WEAPON)
    if prev in MODALS or prev in {"and", "then"} and nxt in BOW_MANNER | {"to", "before"}:
        return "bough"
    if prev in BOW_ADJ:
        # "a low bow" is a greeting unless the line is about archery ("a short bow and a quiver")
        return "beau" if armed and prev in {"short", "small", "simple", "perfect", "another", "little", "traditional"} else "bough"
    if prev in DETS:
        if prev in {"a", "one", "another"} and prev2 in BOW_GIVERS and not armed:
            return "bough"
        if prev in {"his", "her", "their", "my"} and prev2 in {"returned", "with"} and not armed and nxt in {"", "with"}:
            return "bough"
        return "beau"
    if prev in {"i", "we", "they", "you", "all", "everyone", "people", "crowd"} | BOWERS or _plural(prev):
        return "bough" if nxt in BOW_NEXT else None
    if nxt in BOW_MANNER or (n == 0 and nxt in {"to", "before", "down", "your"}):
        return "bough"
    return "beau"


def _resume(w, prev, prev2, low, n, nxt):
    """The CV, or None for the verb."""
    if nxt in {"button", "key", "option", "command", "function", "point"}:
        return None
    before = low[max(0, n - 4):n]
    if prev in {"let's", "lets"} or prev in MODALS or prev.endswith("ly") or prev in SUBJECTS or prev in {"and", "then", "or", "not"}:
        return None
    if prev in {"his", "her", "their"}:
        return None if prev2 in HELPERS else "rezumay"
    if prev in {"a", "an", "the", "my", "your", "our", "every", "each", "this", "no"} or (prev.endswith("'s") and prev2 != ""):
        return "rezumay"
    if prev in {"of", "out", "many", "more", "several", "few", "two", "three", "ten", "hundred"} and w == "resumes":
        return "rezumay"
    # "the thinnest resume", "a strong resume": one owner or article, one word in between, no helper verb before it
    if prev2 in DETS and w == "resume" and (not _plural(prev) or prev.endswith("est")) and not set(before[:-2]) & HELPERS:
        return "rezumay"
    return None


def _lead(prev, prev2, nxt, after):
    if nxt in METAL_NEXT:
        return "led"
    if prev == "as" and prev2 in {"heavy", "grey", "gray", "dull", "dense", "soft", "cold"}:
        return "led"
    if (nxt in {"and", "or"} and after[1:2] and after[1] in METALS) or (prev in {"and", "or"} and prev2 in METALS):
        return "led"
    if prev in {"of", "with", "in", "from"} and prev2 in LEAD_STUFF:
        return "led"
    if nxt == "into" and prev in {"turn", "turned", "turning", "transmute", "transmuting", "change", "changing"}:
        return "led"
    if prev in METAL_PREV and nxt not in NOT_METAL_NEXT and not (prev == "of" and prev2 in {"take", "took", "in"}) \
            and not (prev in {"cold", "heavy", "solid"} and prev2 in {"a", "the"}):
        return "led"
    return None


def _read(prev, prev2, nxt, low, n, names, in_quote):
    """"red", "reed", or None when nothing around it tells."""
    before = low[max(0, n - 5):n]
    after = low[n + 1:]
    habit = any(x in {"often", "usually", "daily", "sometimes", "nightly", "always", "rarely"} for x in after) or any(
        x in {"every", "each"} and any(y in TIME_WORDS or y.rstrip("s") in TIME_WORDS for y in after[k + 1:k + 3])
        for k, x in enumerate(after)) or any(
        x in {"every", "each"} and low[k + 1:k + 2] and low[k + 1].rstrip("s") in TIME_WORDS for k, x in enumerate(low[:n]))
    if prev in {"well", "widely", "been", "being", "was", "were", "is", "are", "be", "just", "already"} | PERFECT:
        return "red"
    k = n - 1   # step over "he never", "ever", "actually" to the helper verb in front of them
    while k >= 0 and n - k <= 4 and (low[k] in SUBJECTS | {"never", "ever", "just", "not", "also", "even", "only"}
                                     or low[k].endswith("ly") or names[k]):
        k -= 1
    if k >= 0 and k != n - 1 and low[k] in PERFECT:
        return "red"
    if k >= 0 and k != n - 1 and low[k] in AUX:
        return "reed"
    if prev in {"never", "always"} and prev2 in THIRD:
        return "red"
    if prev in MODALS or prev == "":
        return "reed"
    if prev in {"him", "me", "us", "them", "her"} and set(before) & HELPERS:
        return "reed"
    if prev == "you" and prev2 in HELPERS | {"if", "when", "whenever"}:
        return "reed"
    if prev in GOOD_READ | DETS:
        return "reed"
    if prev in {"and", "or", "then", "but"}:
        return "reed" if any(x in MODALS and x not in {"did", "never", "always"} for x in before) else "red"
    if prev in {"finally", "quickly", "slowly", "silently", "carefully", "once"}:
        return "red"
    if prev in THIRD or names[n - 1]:
        return "red"      # "he reads" is the present, so a plain "he read" is always past
    if prev in {"i", "you", "we", "they"} or _plural(prev):
        if habit:
            return "reed"
        if not in_quote or set(after) & PAST_TIMES or nxt in DETS - {"no", "every", "any", "some"} | {"it", "about", "in"}:
            return "red"
        return "reed"
    if any(x in DETS for x in before[-3:]):
        return "red"      # "the sign read", "the old man read aloud"
    return None


def _decide(w, low, n, names, in_quote, stop=False):
    """What this word means here, as the spelling key of its sound; None when nothing around it tells."""
    prev = low[n - 1] if n > 0 else ""
    prev2 = low[n - 2] if n > 1 else ""
    after = [] if stop else low[n + 1:]     # stop: a comma or dash follows, so the next word is another clause
    nxt = after[0] if after else ""
    verb = prev in MODALS or (_seen_doing(low, n) and w in {"close", "tear", "live", "wind"} and nxt in WAYS | OBJ_START | {
        "apart", "open", "in", "again", "with"}) or (prev in {"only", "just", "even", "not", "ever"} and prev2 in MODALS)
    if w == "lead":
        return _lead(prev, prev2, nxt, after)
    if w == "read":
        return _read(prev, prev2, nxt, low, n, names, in_quote)
    if w in {"resume", "resumes"}:
        got = _resume(w, prev, prev2, low, n, nxt)
        return got and got + w[6:]
    if w == "close":
        if verb or prev in {"eyes", "doors", "gates", "shops", "lips", "jaws", "curtains"}:
            return "cloze"
        if nxt in OBJ_START and prev not in {"so", "very", "too", "as", "quite", "get", "got", "getting", "stay", "stayed",
                                             "came", "come", "draw", "drew", "up", "keep", "kept", "close", "fairly",
                                             "pretty", "dangerously"}:
            return "cloze"
        return None
    if w == "wound":
        if verb or prev in DETS or prev in WOUND_ADJ:
            return "wooned"
        if nxt in OBJ_START or nxt in SELVES:
            return "wownd"
        if nxt in WAYS and (prev in SUBJECTS or prev in PATHS_ALL or prev in WINDERS or prev in {"that", "which", "and"}):
            return "wownd"
        return None
    if w == "winds":
        if prev in PATHS or (prev in {"it", "which", "that"} and nxt in {"through", "along", "up", "down"}):
            return "wynds"
        return None
    if w in {"tear", "tears"}:
        s = w[4:]
        if (nxt == "in" and (any(TEAR_IN.match(x) for x in after[1:3]) or (not s and not verb and not set(after[1:6]) & {
                "eye", "eyes", "corner", "lashes", "cheek", "gaze"}))) or (prev == "and" and prev2 == "wear"):
            return "tair" + s
        if s:
            return "tairs" if (prev in SUBJECTS or names[n - 1] if n else False) and nxt in DETS | {
                "off", "open", "apart", "through", "into", "it", "at"} else None
        if verb or (n == 0 and nxt in DETS | {"it", "them", "him"}):
            return "tair"
        if prev in {"one", "another"} and nxt not in {"in", "through"}:
            return "teer"
        if prev not in DETS and (_plural(prev) or prev in SUBJECTS) and nxt in OBJ_START | WAYS | {"apart", "open", "at"}:
            return "tair"
        if prev in DETS | {"single", "lone", "last", "another", "one"} and nxt not in {"in", "through"}:
            return "teer"
        return None
    if w == "live":
        if prev in AIRED or (nxt in LYVE_NOUN and prev not in SUBJECTS and not verb):
            return "lyve"
        if prev in {"is", "are", "was", "were", "still"} and (
                nxt == "" or (nxt == "on" and after[1:2] and after[1] in {"air", "television", "tv", "stream", "camera"})):
            return "lyve"
        if verb or prev in SUBJECTS or prev in {"people", "who", "and", "rather"} or nxt in {
                "to", "as", "with", "without", "among", "alone", "like", "here", "there", "forever", "by"} or (_plural(prev) and nxt not in LYVE_NOUN):
            return "liv"
        return None
    if w in {"row", "rows"}:
        if prev2 == "in" and prev == "a":
            return None
        if nxt == "of":
            return None
        if (prev in {"a", "another"} and prev2 == "having") or (prev == "another" and prev2 in QUARREL_VERB):
            return "rao"
        if prev in {"their", "our", "that", "the"} and prev2 in {"after", "since", "during", "despite"} and nxt not in {
                "behind", "ahead", "in", "a", "b"}:
            return "rao"
        if prev in DETS and set(low) & {"upset", "angry", "gossip", "apologize", "apologized", "sulked", "sulking", "argument",
                                        "neighbors", "neighbours", "divorce", "shouted", "quarrel", "makeup", "furious"} \
                and not set(low) & SEATS:
            return "rao"
        if nxt in {"between", "erupted", "broke", "over", "about"} and prev2 in DETS and not set(low) & SEATS:
            return "rao"
        if prev in QUARREL_ADJ or (prev in {"a", "another", "the", "this"} and prev2 in QUARREL_VERB and nxt in QUARREL_NEXT):
            return "rao"
        if prev == "a" and prev2 in {"start", "started", "starting"} and nxt == "at" and not set(low) & SEATS:
            return "rao"
        return None
    if w == "sow":
        return "sau" if prev2 in {"", "the", "a"} and prev in {"the", "a", "old", "fat", "pregnant", "wild"} else None
    if w == "refuse":
        return "reffuse" if prev == "of" or nxt in {"heap", "heaps", "pile", "piles", "bin", "collector"} else None
    if w == "bows":
        if prev in BOW_ADJ | {"exchanged", "exchanging", "respectful"} and not set(low) & WEAPON:
            return "boughs"
        if (prev in {"he", "she"} or (n and names[n - 1])) and nxt not in {"and", "of"}:
            return "boughs"
        return None
    if w == "wind":
        if prev in {"stairs"} | {p + "s" for p in PATHS} and nxt in WAYS:
            return "wynd"
        if nxt in {"down", "up"} and prev not in {"the", "a"} and _seen_doing(low, n):
            return "wynd"
        if prev not in DETS | {"cold", "icy", "strong", "north", "south", "east", "west", "warm", "gentle", "fierce", "the",
                               "of", "solar", "high", "against", "into", "in"}:
            if verb and prev not in MODALS:
                return "wynd"
            if prev in MODALS and not (nxt in {"and", "or"} or (nxt == "" and prev2 not in {
                    "began", "began", "started", "continued", "seemed", "going", ""})):
                return "wynd"
            if prev not in MODALS and not prev.endswith("ing") and nxt in OBJ_START and nxt not in {"in", "through", "around"}:
                return "wynd"
        return None
    if w == "dove":
        return None if prev in DETS | {"white", "grey", "gray", "mourning", "turtle", "like", "as", "peace", "little", "rock",
                                       "wild", "dove"} else "dohv"
    if w == "minute":
        return "mynute" if nxt in MINUTE_NEXT else None
    if w == "bass":
        return "bas" if nxt in BASS_FISH_NEXT or prev in BASS_FISH_PREV else None
    if w == "bow":
        return _bow(prev, prev2, nxt, low, n, after)
    return None


# What each engine already says when left alone; that reading needs no respelling.
KOKORO_OWN = {"beau", "wooned", "leed", "teer", "reed"}


def _fix_sentence(sentence, in_quote, mode="kokoro", log=None):
    toks = re.findall(r"[A-Za-zéÉ'’]+|[^A-Za-zéÉ'’]+", sentence)
    words = [(i, t) for i, t in enumerate(toks) if re.match(r"[A-Za-zéÉ]", t) or t[0] in "'’" and len(t) > 1]
    low = [t.lower().replace("’", "'") for _, t in words]
    names = [t[:1].isupper() and k > 0 and low[k] not in SUBJECTS | DETS | MODALS for k, (_, t) in enumerate(words)]
    for n, (i, t) in enumerate(words):
        w = low[n]
        if w not in WORDS:
            continue
        gap = toks[i + 1] if i + 1 < len(toks) else ""
        new = _decide(w, low, n, names, in_quote, bool(re.search(r"[,;:()\u2014\u2013]|--|\.\.", gap)))
        if mode == "studio":
            if new in KOKORO_OWN | {"liv"}:
                new = None
            out = "résumé" + w[6:] if new and new.startswith("rezumay") else STUDIO.get((w, new))
            if out is None and new and (w, new) not in STUDIO:
                out = new
        elif mode == "cmu":
            out = CMU.get(new) if new else None
        elif mode == "edge":
            out = EDGE.get(new) or (new and new.startswith("rezumay") and new) or None
        elif new in KOKORO_OWN:
            out = None
        elif new and new.startswith("rezumay"):
            out = "résumé" + w[6:]
        else:
            out = KOKORO.get(new, new)
        if out:
            if mode != "cmu":
                out = _cap(t, out)
            if out == t and mode == "edge":
                continue
            toks[i] = out
            if log is not None:
                log.append((t, out))
    return "".join(toks)


WORDS = {"lead", "read", "resume", "resumes", "close", "wound", "winds", "tear", "tears", "live", "row", "rows", "sow", "refuse",
         "bows", "wind", "dove", "minute", "bass", "bow"}


# Interjections espeak spells out letter by letter ("H-U-H"). Longest first so "uh-huh" wins over "huh".
INTERJECTIONS = [
    (r"mm+[\s-]*h?m+", "mm hum"), (r"uh[\s-]+huh", "uh hah"), (r"uh[\s-]+uh", "uh uh"),
    (r"h+m+", "hum"), (r"huh+", "hah"), (r"tsk(?:[\s-]*tsk)*", "tisk"), (r"heh+", "hehh"),
]
_INTERJ_RE = re.compile(r"(?<![A-Za-z'\-])(" + "|".join(p for p, _ in INTERJECTIONS) + r")(?![A-Za-z'])",
                        re.IGNORECASE)


def _interj(mo):
    w = mo.group(0)
    for pat, new in INTERJECTIONS:
        if re.fullmatch(pat, w, re.IGNORECASE):
            return _cap(w, new)
    return w


def respell_interjections(text):
    return _INTERJ_RE.sub(_interj, text) if text else text


_user = {"mtime": None, "map": {}, "path": None}


def set_user_file(path):
    _user["path"] = path


def _user_map():
    p = _user["path"]
    if not p or not os.path.exists(p):
        return {}
    try:
        m = os.path.getmtime(p)
        if m != _user["mtime"]:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            _user["map"] = {str(k).lower(): str(v) for k, v in data.items() if k and v}
            _user["mtime"] = m
    except (OSError, ValueError):
        pass
    return _user["map"]


def user_version():
    m = _user_map()
    return str(len(m)) + ":" + str(_user["mtime"] or 0)


def fix_edge(text):
    """The cloud voice: only the words said two ways, nothing else about the text changes."""
    if not text or not _EDGE_HAS.search(text):
        return text
    return _by_sentence(_CV_ACCENT.sub(lambda m: m.group(1) + "ezumay" + m.group(2), text), "edge", None)


# With its accents the cloud voice says this word "re-zoom", the very thing the accents were meant to stop.
_CV_ACCENT = re.compile(r"\b([Rr])(?:\u00e9sum\u00e9|esum\u00e9|\u00e9sume)(s?)(?!\w)")
_EDGE_HAS = re.compile(r"\b(?:" + "|".join(sorted(WORDS)) + r"|r[e\u00e9]sum\u00e9s?|r\u00e9sumes?)(?!\w)", re.I)


def _by_sentence(text, mode, log):
    out = []
    in_quote = False
    for part in re.split(r'(["\u201c\u201d])', text):
        if part in ('"', "\u201c", "\u201d"):
            in_quote = (part == "\u201c") or (part == '"' and not in_quote)
            if part == "\u201d":
                in_quote = False
            out.append(part)
            continue
        sentences = re.split(r"(?<=[.!?])(\s+)", part)
        out.append("".join(s if s.isspace() else _fix_sentence(s, in_quote, mode, log) for s in sentences))
    return "".join(out)


def fix(text, cmu=False, mode=None, log=None):
    """Text ready for an engine. mode: "kokoro" (default, respell the unusual reading for espeak),
    "studio" (respell every homograph reading for VoiceStudio) or "cmu" (exact CMU sounds).
    log, if a list, gets one (original word, respelled) pair per change."""
    if not text:
        return text
    mode = mode or ("cmu" if cmu else "kokoro")
    if mode != "cmu":
        # Numbers, abbreviations and symbols as words ("$5", "Henry VIII", "1847", "Dr."): espeak
        # reads these backwards or spells them out (tools/textexpand.py has the measured list).
        text = textexpand.expand(speechclean.cv_accents(text), mode)
    text = _by_sentence(text, mode, log)
    if mode != "cmu":
        text = respell_interjections(text)
    m = _user_map()
    if m:
        pat = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(m, key=len, reverse=True)) + r")\b",
                         re.IGNORECASE)
        text = pat.sub(lambda mo: m.get(mo.group(0).lower(), mo.group(0)), text)
    return text
