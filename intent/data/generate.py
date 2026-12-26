#!/usr/bin/env python3
"""Generate the N4 training and development sets from templates (stdlib only).

Run from the repository root:

    python3 intent/data/generate.py

Writes intent/data/train.tsv and intent/data/dev.tsv. Output is fixed for a
fixed seed and Python's `random` module (docs/work-orders.md N4).

Each line is `intent<TAB>text<TAB>tags`: one BIO tag per token, where tokens
follow the shared rule in intent/README.md ("Tokens"): lower-case ASCII, then
maximal runs of a-z and 0-9; every other character separates tokens. The
trainer re-tokenizes `text` and refuses a line whose token count differs from
its tag count, so this file and the Rust tokenizer check each other.

The hand-written test set (intent/data/test.jsonl) was committed before this
file existed and is never read here. Template phrasings were written by the
same author as that test set; the training log reports how many test lines
appear verbatim in train.tsv, and the score without them.
"""

from __future__ import annotations

from pathlib import Path
import json
import random
import re

OUT = Path(__file__).resolve().parent
TOKEN = re.compile(r"[a-z0-9]+")

INTENTS = (
    "chat", "apps.open", "files.find", "files.open", "media.play_pause", "media.next",
    "media.previous", "volume.up", "volume.down", "volume.mute", "system.lock", "time.now",
    "timer.set", "memory.save",
    # N4b (docs/work-orders.md): the N5 skills.
    "music.play", "docs.pdf", "docs.word", "docs.text",
)


def tokens(text: str) -> list[str]:
    """The shared rule: ASCII lower-case, then runs of [a-z0-9]."""
    lowered = "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in text)
    return TOKEN.findall(lowered)


# --- slot values ---------------------------------------------------------------

APP_NAMES = sorted(set(
    "spotify vlc notepad calculator calc chrome firefox edge brave opera safari vscode code word excel "
    "powerpoint outlook onenote teams zoom skype slack discord telegram whatsapp signal steam minecraft roblox "
    "paint gimp krita blender inkscape audacity obs premiere photoshop lightroom terminal cmd powershell bash "
    "konsole explorer files finder nautilus settings camera photos gallery music mail calendar clock alarms notes "
    "anki obsidian notion evernote kicad pycharm intellij eclipse atom libreoffice writer impress okular evince "
    "acrobat browser editor gedit kate vim emacs thunderbird virtualbox docker postman figma canva itunes winamp "
    "rhythmbox kodi plex netflix youtube chess solitaire minesweeper recorder maps weather news".split()
) | {
    "vs code", "visual studio", "visual studio code", "obs studio", "file explorer", "file manager",
    "control panel", "task manager", "system monitor", "command prompt", "sticky notes", "music player",
    "media player", "video player", "text editor", "web browser", "pdf reader", "adobe reader",
    "arduino ide", "android studio", "sublime text", "davinci resolve", "epic games", "prime video",
    "youtube music", "snipping tool", "voice recorder", "paint 3d", "google chrome", "microsoft word",
    "microsoft excel", "ms word", "ms excel", "libreoffice writer", "apple music", "windows terminal",
})

QUERIES = sorted(set("""physics notes|chapter 3|chapter 7 notes|budget 2026|budget|resume|cv|invoice|invoice 17
tax return|holiday photos|maths homework|math homework|chemistry lab report|lab report|project proposal
assignment 5|lecture slides|week 3 slides|syllabus|timetable|exam timetable|passport scan|report|essay draft
notes|song list|recipe|pasta recipe|birthday video|wedding photos|bank statement|salary slip|electricity bill
rent agreement|offer letter|thesis|thesis draft|presentation|flashcards|exam schedule|class 12 physics
organic chemistry notes|calculus notes|trigonometry worksheet|biology diagrams|history essay|english poem
admission form|fee receipt|marksheet|certificate|internship report|cover letter|meeting minutes|grocery list
travel itinerary|train ticket|boarding pass|insurance policy|medical report|prescription|warranty card
user manual|guitar chords|piano sheet music|workout plan|diet chart|reading list|book summary|research paper
lab manual|practical file|question paper|sample paper|answer key|study plan|revision notes|formula sheet
periodic table|map of india|family photos|school photos|college id|aadhaar card|pan card|driving licence
car insurance|phone bill|wifi bill|loan documents|project report|final report|annual report|sales data
attendance sheet|time table|class notes|lecture 4|module 2 notes|unit 3 notes|chapter 12 summary""".replace("\n", "|").split("|")))

LABELS = sorted(set("""stretch|drink water|check the oven|take a break|call mom|call dad|leave for class|take my medicine
check the rice|start revising|the pasta|laundry|the meeting|tea|workout|turn off the stove|feed the cat
water the plants|take the cake out|join the call|go to sleep|study physics|walk the dog|pick up my sister
send the email|submit the assignment|check the washing machine|move the car|eggs|the eggs|coffee|lunch
stand up|rest my eyes|start homework|leave for the bus|call the doctor|charge my phone|switch off the geyser""".replace("\n", "|").split("|")))

NOTES = sorted(set("""my exam is on Monday|the wifi password is on the router|Mom's birthday is June 5|I parked on level 2
the library closes at 8|the physics test covers optics|buy milk on friday|the meeting moved to Friday
chapter 4 is not in the syllabus|I owe Ravi 200 rupees|my locker code is 4312|dentist appointment next Tuesday at 4
the bus leaves at 7:15|my bike key is in the drawer|the project is due on the 20th|Priya's number ends with 4521
the plumber comes on Saturday|I lent my charger to Aman|the rent is due on the 1st|my roll number is 23
the gas cylinder was booked today|the maths tutor charges 500 per class|my passport expires in March
the spare key is under the pot|I need to renew my library card|the doctor said to drink more water
my blood group is B positive|the train is at platform 3|the password hint is my first school
the chemistry practical is on Wednesday|grandma likes jasmine tea|the shoe size I need is 9
I promised to call Neha back|the cricket match starts at 3|the refund will come in 5 days
the cat's vaccine is due in May|Sunday is the family dinner|my coach wants me there at 6
the router admin password is on the box|my seat is 14B|the parcel will arrive tomorrow|my next haircut is due
the lab coat is in the cupboard|exam hall is room 204|the charger is in my bag|I left my umbrella at Rahul's""".replace("\n", "|").split("|")))

# N4b lists. Written after intent/data/test2.jsonl was committed (04dd48a) and
# kept free of every test2 argument value; docs/logs/n4b-evidence.log checks it.
MUSIC = sorted(set("""blinding lights|perfect|believer|senorita|let it be|imagine|wonderwall|numb|in the end
thunder|radioactive|counting stars|see you again|faded|closer|levitating|dynamite|channa mereya|kal ho naa ho
chaiyya chaiyya|raabta|zinda|malang|the weeknd|taylor swift|ed sheeran|imagine dragons|linkin park|queen
the beatles|ar rahman|shreya ghoshal|lata mangeshkar|kishore kumar|atif aslam|bts|eminem|adele|rock|pop
hip hop|country|blues|reggae|edm|bollywood|punjabi|sufi|ghazals|instrumental|piano|white noise|ocean waves
study beats|chill vibes|party playlist|focus playlist|road trip playlist|sleep playlist|morning playlist
90s hits|old bollywood|guitar covers|kids songs playlist|meditation music playlist
rain sounds|forest sounds|bird sounds|nature sounds|soft piano|soft rock|calm guitar|fireplace sounds
lofi hip hop|carnatic violin|old ghazals|motivational songs|workout songs|sad songs|romantic songs
a r rahman|r d burman|s d burman|k k|a p dhillon|m s subbulakshmi|b praak|j cole|p diddy""".replace("\n", "|").split("|")))

TITLES = sorted(set("""lab results|chemistry homework|trip plan|packing list|book summary|monthly budget|exam timetable
study plan|birthday invitation|cover letter|resignation letter|complaint letter|recipe ideas|movie list
reading list|daily journal|workout routine|chapter 4 summary|history assignment|biology diagrams|math formulas
vocabulary words|team roles|event checklist|garden plan|the water cycle|climate change|world war two
the solar system|indian independence|newton's laws|my goals|weekend plans|contact list|expense report
lesson plan|speech draft|debate points|science fair ideas|thank you note|notice for class|travel diary
grocery run|semester plan|lab report 3|unit 5 revision|tuition fees""".replace("\n", "|").split("|")))

BODIES = sorted(set("""agenda for the review|milk bread and butter|call the bank on friday|buy batteries and tape
chapter 2 and 3|meet at 5 pm|notes from the lecture|ideas for the science fair|items to pack
questions for the teacher|list of chores|dinner plans|names of the team|steps of the experiment
topics for revision|pay the fees by the 10th|bring the charger and the cable""".replace("\n", "|").split("|")))

# A file query keeps the words naming its type or number (N4b convention).
FILE_SUFFIXES = ["", "", "", "", " pdf", " docx", " 2025", " 3", ".pdf", ".docx", ".xlsx", " slides", " notes"]
# N4g: every hand-written set keeps "document", "papers", "photo" ... in the query
# and drops only "file" ("open the insurance policy document" -> "insurance policy
# document"). v5 had templates that dropped "document" and "papers"; they are gone,
# and these words now end a query value instead.
FILE_SUFFIXES += [" document", " papers", " photo", " form", " scan", " copy", " folder"]


def file_query(rng: random.Random) -> str:
    base = rng.choice(QUERIES)
    return base + rng.choice(FILE_SUFFIXES) if not base[-1].isdigit() else base


# N4c: half of all slot values are random, so a span is learned by its position
# in the sentence, not by memorising a list (docs/work-orders.md N4c).
WORDS = (OUT / "words.txt").read_text(encoding="utf-8").split()
SYLLABLES = ("ka ri dho ma na te shi ro la vi su pa ge mo ya ha re zu bo ki dil se jo an ra ta ng ku "
             "mi lo ve sa de ba tu pre san gu chi").split()


def pseudo_word(rng: random.Random) -> str:
    return "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(1, 3)))


# N4e: test3 showed spans stopping at the first small word inside a value
# ("blue in green" -> "blue", "Rohan owes me 300" -> "Rohan owes"): words.txt
# has no such words, so random values never held one. Now they sometimes do.
CONNECTORS = ("in", "to", "for", "the", "of", "on", "with", "and", "from", "at", "me", "my", "up", "new",
              "a", "is", "for the", "to the", "of the", "in the", "on the", "is in", "needs", "owes me", "by")


def _template_words() -> list[str]:
    """N4e: every word the templates and fixed chat use. A random value sometimes
    borrows one ("wedding guest list", "music festival tickets", "pick up the
    dry cleaning"), so a word that is often outside a span ("list", "music",
    "pick") is still read by its place in the sentence."""
    found: set[str] = set()
    for lines in TEMPLATES.values():
        for line in lines:
            found.update(tokens(PART.sub(" ", line)))
    for line in CHAT_FIXED + HARD_NEGATIVE_TEMPLATES + CHAT_FRAMES:
        found.update(tokens(re.sub(r"\{\w+\}", " ", line)))
    for values in (QUERIES, MUSIC, TITLES, LABELS):
        for value in values:
            found.update(tokens(value))
    # N4g: and the words that fill the hard negatives ("open the gate" is chat, but
    # test5's "open my gate exam admit card" is files.open and was missed).
    for values in FILLS.values():
        for value in values:
            found.update(tokens(value))
    return sorted(found - TITLE_ENDS)


# N4g: words that end a document title in the docs templates ("called X saying Y",
# "named X with Y"). v5 borrowed them into random values (its train.tsv has the
# title "saying application close", and "with" from CONNECTORS in many titles), while
# test3 and test5 show titles running on past "saying" ("errands saying pick",
# "grocery saying rice") and "with" ("parent meeting with points to"). A title
# value never holds one now; queries, labels and notes still may.
TITLE_ENDS = {"saying", "called", "named", "titled", "with"}

# N4g: words with an apostrophe are two tokens ("don't" -> "don", "t"). v5's
# random values never held one, so "play don't stop me now" gave "t stop".
CONTRACTIONS = ("don't", "can't", "won't", "i'm", "it's", "you're", "we're", "let's", "that's", "ain't",
                "isn't", "didn't", "i'll", "she's", "he's", "they're", "o'clock", "rock 'n' roll", "y'all")


_BORROWED: list[str] = []


def _word(rng: random.Random, borrow: bool, first: bool = False) -> str:
    if not _BORROWED:
        _BORROWED.extend(_template_words())
    roll = rng.random()
    if borrow and roll < (0.5 if first else 0.3):
        return rng.choice(_BORROWED)
    return rng.choice(WORDS) if roll < 0.72 else pseudo_word(rng)


def filler(rng: random.Random, low: int = 1, high: int = 4, borrow: bool = False) -> str:
    """1-4 unfamiliar tokens: words from words.txt, made-up words, sometimes a number.
    N4e: from two parts on, small words sometimes join them."""
    # N4g: the first word of a value is borrowed more often: v6 runs cut values that
    # start with a word the templates use outside slots ("gate exam admit card",
    # "cricket team photo", "last month's electricity bill" lost their first word).
    parts = [_word(rng, borrow, first=index == 0) for index in range(rng.randint(low, high))]
    if rng.random() < 0.1:  # N4g
        parts.insert(rng.randrange(len(parts) + 1), rng.choice(CONTRACTIONS))
    if rng.random() < 0.25:  # N4e: was 0.15; numbers inside names ("grade 11 chemistry")
        parts.insert(rng.randrange(len(parts) + 1), str(rng.randint(1, 2030)))
    if len(parts) >= 2 and rng.random() < 0.45:
        for _ in range(rng.randint(1, len(parts) - 1)):
            parts.insert(rng.randrange(1, len(parts)), rng.choice(CONNECTORS))
    return " ".join(parts)


NUMBER_WORDS = {
    1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
    10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen", 15: "fifteen", 16: "sixteen",
    17: "seventeen", 18: "eighteen", 19: "nineteen", 20: "twenty", 30: "thirty", 40: "forty", 50: "fifty",
}


def number_word(n: int) -> str:
    if n in NUMBER_WORDS:
        return NUMBER_WORDS[n]
    tens, ones = divmod(n, 10)
    return f"{NUMBER_WORDS[tens * 10]} {NUMBER_WORDS[ones]}"


def duration(rng: random.Random) -> str:
    """A spoken duration; the runtime parses it back (novacore/src/novacore/intent.py)."""
    roll = rng.random()
    if roll < 0.12:
        return rng.choice(["an hour", "half an hour", "one hour", "a minute", "an hour and a half", "two hours",
                           "1 hour", "2 hours", "3 hours", "1 hr", "2 hrs", "a quarter of an hour"])
    minutes = rng.choice([1, 2, 3, 4, 5, 5, 7, 8, 10, 10, 12, 15, 15, 20, 20, 25, 30, 35, 40, 45, 45, 50, 55, 60, 90, 120])
    unit = rng.choice(["minutes", "minutes", "minutes", "mins", "min", "minute"] if minutes != 1 else ["minute", "min"])
    if minutes > 1 and unit == "minute" and rng.random() < 0.5:
        unit = "minutes"
    if minutes < 60 and rng.random() < 0.3:
        return f"{number_word(minutes)} {unit}"
    return f"{minutes} {unit}"


# --- templates -------------------------------------------------------------------
# {app} {query} {num} {label} {text} are slots; everything else is tagged O.

TEMPLATES: dict[str, list[str]] = {
    "music.play": [
        "i want to hear {music}", "play {music} for me", "play the song {music}",  # N4e
        # N4g: "songs" stays in the query, "music" does not: the hand-written sets
        # keep "songs" 2 times of 3 and drop "music" 5 times of 7 (v5 dropped both).
        "play {music}", "play some {music}", "play {music} music", "play {music} on spotify",
        "put on {music}", "put on some {music} music", "i want to listen to {music}", "listen to {music}",
        "start playing {music}", "can you play {music}", "play my {music}", "play {music} from spotify",
        "i'd like to hear {music}", "queue up {music}", "play me {music}", "play {music} please",
    ],
    "docs.pdf": [
        "make a pdf named {title}", "create a new pdf called {title}",  # N4e
        "make a pdf called {title}", "create a pdf named {title}", "make a pdf titled {title}",
        "create a pdf about {title}", "write a pdf named {title}", "new pdf called {title}",
        "make a pdf called {title} with {body}", "create a pdf named {title} saying {body}",
        "make a new pdf document called {title}", "create a pdf file named {title}", "make me a pdf about {title}",
        "generate a pdf called {title}", "make a pdf on {title}",
    ],
    "docs.word": [
        "make a word file named {title}", "start a word document named {title}",  # N4e
        "create a word document named {title}", "make a word doc called {title}", "make a new document called {title}",
        "create a document about {title}", "start a new word file called {title}", "new document titled {title}",
        "make a docx called {title}", "create a document called {title} with {body}",
        "make a word document named {title} saying {body}", "write a document called {title}",
        "create a new word document about {title}", "make a document titled {title}", "new word doc named {title}",
    ],
    "docs.text": [
        "create a text file named {title} with the text {body}", "make a txt file called {title} with the words {body}", "make a note called {title} with the text {body}",  # N4f
        "create a note called {title} saying {body}", "start a new text file called {title}", "make a text file called {title} with the text {body}",  # N4e
        "create a text file named {title}", "create a note called {title}", "make a text file called {title}",
        "new text document named {title}", "create a text document called {title} saying {body}",
        "make a txt file named {title}", "make a note called {title} with {body}", "create a plain text file called {title}",
        "write a text file named {title}", "new note titled {title}",
    ],
    "apps.open": [
        "open {app} for me nova", "please open {app} for me", "open {app} for me please",  # N4f
        "open {app}", "launch {app}", "start {app}", "run {app}", "fire up {app}", "bring up {app}",
        "open up {app}", "open the {app} app", "launch the {app} application", "start up {app}",
        "i want to use {app}", "get {app} running", "load {app}", "open {app} app", "start the {app} program",
        "boot up {app}", "can you launch {app}", "switch to {app}", "go to {app}", "show {app}",
        "open {app} for me", "i need {app}", "start {app} please", "open the {app}", "run the {app} app",
        "open a {app}", "open an {app}", "start a {app}", "get me a {app}", "launch a new {app} window",
    ],
    "files.find": [
        "where is the {query}", "where's my {query}", "where has my {query} gone", "where can i find my {query}",  # N4f
        "find any file about {query}", "find any files on {query}", "is there any file about {query}",  # N4g
        "find anything named {query}", "find the {query}", "where did i keep the {query}", "find a file named {query}", "search my computer for {query}",  # N4e
        "find {query}", "find my {query}", "search for {query}", "look for {query}", "where is my {query}",
        "where are my {query}", "locate {query}", "locate my {query}", "search my files for {query}",
        "find files named {query}", "find the file {query}", "list files about {query}", "find the {query}",
        "do i have a file called {query}", "search {query} in my documents", "find documents about {query}",
        "look for my {query}", "where did i save {query}", "where did i put my {query}", "search for my {query}",
        "list files with {query} in the name", "show files matching {query}", "any files called {query}",
        "search the folder for {query}", "find every file with {query}", "is there a file named {query}",
    ],
    "files.open": [
        "show me the {query}", "open my {query} please", "show me my {query} file", "open up the {query}",  # N4e
        "open the file {query}", "open my {query}", "open the document {query}",
        "open the {query} file", "open my {query} file", "show me the {query} file", "pull up the {query}",
        "pull up my {query}", "open {query} file", "can you open my {query}",
        "open the document called {query}", "open the file called {query}", "show me my {query}",
        "display my {query}", "open up my {query}", "read my {query} file",
        "open the {query}", "open {query}",
    ],
    "media.play_pause": [
        "hit pause", "hit pause on the video", "hit pause on the lecture video", "pause the lecture", "pause the class recording", "hit play on the video",  # N4f
        "resume playing", "hold the song for a second", "hold the music for a minute", "pause for a second", "unpause the music", "pause what is playing", "resume the playback",  # N4e
        "carry on playing", "carry on playing the song", "carry on with the music", "keep the music going", "go on playing the song",  # N4g
        "pause", "pause the music", "pause music", "play", "resume", "resume the music", "resume playback",
        "play music", "continue playing", "stop the music", "pause the video", "play the song",
        "unpause", "hit play", "hold the music", "pause the song", "pause playback", "resume the song",
        "play some music", "start the music again", "continue the music", "stop the song", "pause it",
        "play it", "keep playing", "continue playing the song", "pause the movie", "resume the video",
    ],
    "media.next": [
        "skip this boring song", "skip this annoying song", "skip this sad one", "this song is boring skip it", "skip this slow song",  # N4f
        "skip to the next one", "move on to the next track", "play another one",  # N4e
        "next song", "next track", "skip", "skip this song", "skip track", "play the next song",
        "go to the next track", "next", "change the song", "skip ahead", "skip this one", "next one",
        "play the next track", "move to the next song", "skip to the next song", "next song please",
        "i don't like this song skip it", "another song", "skip this track", "go to the next song",
    ],
    "media.previous": [
        "go back one track", "go back to the previous one", "previous track nova",  # N4e
        "previous song", "previous track", "go back a song", "go back a track", "play the previous track",
        "back one track", "replay the previous song", "previous", "go to the previous song",
        "play the last track again", "back to the previous song", "previous one", "go back to the last song",
        "previous track please", "rewind to the previous song", "play the song before this",
    ],
    "volume.up": [
        "increase the volume by a notch", "turn it up a notch", "volume up a notch", "raise it by a notch", "increase the volume by a bit",  # N4f
        "volume up a little", "turn it up a little", "raise the volume a little bit", "make it a bit louder",  # N4e
        "volume up", "turn up the volume", "turn the volume up", "turn it up", "louder", "make it louder",
        "increase the volume", "raise the volume", "crank it up", "turn the sound up", "more volume",
        "boost the volume", "increase volume", "a bit louder", "louder please", "pump up the volume",
        "turn it up a bit", "up the volume", "can you make it louder", "i can barely hear it turn it up",
    ],
    "volume.down": [
        "turn it down a notch", "lower the volume by a notch", "decrease the volume by a bit", "bring it down a notch",  # N4f
        "volume down a little", "turn it down a little", "lower the volume a bit", "make it a little quieter",  # N4e
        "volume down", "turn down the volume", "turn the volume down", "turn it down", "quieter",
        "make it quieter", "lower the volume", "decrease the volume", "too loud", "it is too loud",
        "reduce the volume", "softer", "a bit quieter", "lower it", "turn the sound down", "less volume",
        "bring the volume down", "softer please", "its too loud", "make it softer",
    ],
    "volume.mute": [
        "mute", "mute the sound", "unmute", "mute audio", "silence", "mute everything", "toggle mute",
        "turn off the sound", "sound off", "unmute the speakers", "mute the speakers", "mute it",
        "mute the volume", "silence please", "kill the sound", "turn the sound back on", "unmute audio",
        "mute the computer",
    ],
    "system.lock": [
        "lock the computer while i am away", "lock my pc while i am gone", "lock the screen before i leave", "i will be right back lock it", "lock the laptop while i am away",  # N4f
        "lock my workstation", "lock the workstation", "lock my system", "lock the work computer", "lock my desktop",  # N4g
        "lock", "lock my computer", "lock the screen", "lock my pc", "lock the laptop", "lock it",
        "lock the system", "lock my screen", "screen lock", "lock the computer", "lock my laptop",
        "i'm stepping away lock the screen", "lock the pc now", "lock up the computer", "lock the desktop",
        "lock this machine", "secure the screen", "lock my machine",
    ],
    "time.now": [
        "what's the time in my place now", "what time is it here", "what's the local time", "what is the time where i am", "tell me the local time",  # N4f
        "what day of the week is it", "which day of the week is today", "what month is it", "which month is it", "what year is it",  # N4g
        "what time is it", "what's the time", "tell me the time", "time please", "current time",
        "what is the time now", "what's today's date", "what day is it", "what is the date today",
        "which day is today", "date and time", "what's the date", "what is the time", "the time please",
        "what time is it now", "what's the time right now", "today's date", "what date is it",
        "do you know the time", "can you tell me the time", "what day is today", "time check",
        "what is today's date", "what's the day today",
    ],
    "timer.set": [
        "wake me up in {num}", "wake me in {num}", "wake me up after {num}", "wake me up in {num} to {label}",  # N4f
        "set a timer for {num}", "timer {num}", "remind me in {num} to {label}", "set a {num} timer",
        "start a {num} timer for {label}", "in {num} remind me to {label}", "ping me in {num}",
        "count down {num}", "remind me to {label} in {num}", "{num} timer for {label}",
        "set a timer for {label} for {num}", "set timer {num}", "start a timer for {num}",
        "remind me after {num} to {label}", "alert me in {num}", "set a {num} timer for {label}",
        "timer for {num} please", "in {num} tell me to {label}", "give me a {num} timer",
        "remind me in {num}", "set an alarm for {num} from now", "start a countdown of {num}",
    ],
    "memory.save": [
        "make a note that {text}", "write down that {text}", "note down {text}", "save a note saying {text}",  # N4e
        "remember that {text}", "remember {text}", "note that {text}", "make a note that {text}",
        "save a note {text}", "save this note {text}", "write down that {text}", "don't let me forget that {text}",
        "keep in mind that {text}", "jot down {text}", "add a note {text}", "please remember {text}",
        "store this {text}", "note {text}", "make a note {text}", "remember this {text}",
        "save a note that {text}", "note down that {text}", "can you remember that {text}",
        "don't let me forget {text}", "please note {text}", "keep a note that {text}",
        "write this down {text}", "add to my notes {text}", "put a note that {text}",
    ],
}

# Chat: questions and conversation, and hard negatives that share words with actions.
CHAT_FIXED = """what is photosynthesis|explain newtons third law|how are you|tell me a story|who painted the mona lisa
what is the capital of japan|help me plan my week|explain the pythagoras theorem|summarize world war two
write a poem about the sea|what should i cook today|i am feeling sad|good night|thank you so much
what are your features|what is your name|translate thank you into french|solve 3x - 5 = 10
why do leaves change colour|how far is the moon|give me motivation to study|suggest a name for my dog
will it be sunny on sunday|how does the heart pump blood|what is the difference between speed and velocity
recommend a movie|explain object oriented programming|what is 20 percent of 150|how do i make coffee
tell me about the taj mahal|what is artificial intelligence|quiz me on biology|i am so bored
what's your favourite food|how long is a football match|convert 10 kg to pounds|who invented the telephone
what does cpu stand for|write a letter to my principal|do you like movies|hello|hi nova|hey there
good morning|good evening|ok thanks|that's great|you are funny|can we talk|i need advice
what is the meaning of life|how do airplanes fly|what is gravity|tell me something interesting
what is a black hole|how do i improve my handwriting|teach me python|what is html
explain the water cycle|how many bones are in the human body|what is inflation|who is the president of india
how do i say sorry to a friend|is coffee bad for you|how much water should i drink|what is a prime number
explain democracy|what are the planets|how to learn faster|why is exercise important|what is an atom
can you explain fractions|what is a verb|help me write an essay|i passed my exam|i failed my test
how do i stay focused|what is a good morning routine|what happened in 1857|who was gandhi
explain climate change|how does the internet work|what is a virus|what is a noun|tell me a riddle
""".replace("\n", "|").split("|")

HARD_NEGATIVE_TEMPLATES = [
    # volume (geometry and other senses)
    "what is the volume of a {shape}", "how do you calculate the volume of a {shape}", "volume of a {shape} with side {n}",
    "find the volume of a {shape}", "why is my {device} volume so low", "the volume of {stuff} is too much",
    "what is the formula for the volume of a {shape}", "how loud is a jet engine",
    # open
    "how do i open a {thing} in {lang}", "what does open source mean", "is the {place} open on {day}",
    "how to open a {object}", "give me examples of open ended questions", "when does the {place} open",
    "what are open and closed circuits", "is it open today", "how do i open a bank account",
    # find (maths and life)
    "find the derivative of {expr}", "find x if {n}x = {m}", "find the area of a {shape2} of radius {n}",
    "how do i find my purpose", "find the roots of {expr}", "find the value of {expr}", "find the integral of {expr}",
    "help me find a good {thing2}", "how do i find a job", "find the mean of {n} {m} and {k}",
    # time
    "what time zone is {country} in", "what is the time complexity of {algo}", "how much time does {event}",
    "what time does the {place} close", "is time travel possible", "time is money meaning",
    "how long does it take to {activity}", "what time should i sleep",
    # lock
    "how do i lock a {object} without a key", "what is a deadlock", "explain the lock and key model",
    "what does lockdown mean", "i locked myself out", "how does a smart lock work",
    # media words
    "what is the next prime after {n}", "who was the previous {role}", "what does pause mean in music",
    "how do i mute someone on {platform}", "is play a verb", "what is the next step in {process}",
    "what is the play {play} about", "play a game with me", "the last song was great", "next time i will do better",
    "stop talking", "what is the previous question", "skip counting by {n}", "what does skip mean",
    "who sang the song {song}", "what is your favourite song", "recommend some music",
    # timer and set
    "how do i set up {software}", "what is set theory", "how does a timer work in {lang}", "set the table",
    "how many minutes are in a {period}", "remind me what {concept} is", "what is a reminder",
    "set a goal for me", "how do i set boundaries",
    # memory
    "remember when we talked about {concept}", "do you remember my name", "what do you remember about me",
    "i can't remember the formula for {concept}", "how can i remember things better",
    "note the difference between {concept} and {concept2}", "what is a musical note", "do you remember {concept}",
    "remember me", "i forgot my password",
    # apps
    "launch date of {mission}", "start a conversation", "how do i run a {distance} faster",
    "what is {app} used for", "is {app} better than {app2}", "{app} or {app2} which is better",
    "how does a {app} work", "what are the best settings for my {device}", "my computer is slow why",
    "how do i install {app}", "why does {app} keep crashing", "what is the latest version of {app}",
    "who made {app}", "is {app} free",
    # N4b: writing and making that NOVA cannot do as an action.
    "write an email to {person}", "write a letter to {person}", "draft an email to {person}",
    "write an essay on {topic}", "write a story about {topic}", "compose a poem about {topic}",
    "write a poem about {topic}", "write a speech about {topic}", "help me write an email to {person}",
    "how do i make a pdf", "how do i format a word document", "what is a pdf", "what is a docx file",
    "convert my notes to pdf", "can you convert this file", "what is a playlist", "what song is playing",
    "who sang {song}", "who wrote the song {song}", "is spotify free", "which is better spotify or {app2}",
    "play chess with me", "let's play a game", "make me a {food}", "how do i make {food}",
    "suggest a strong password", "create an account for me", "start a new {thing3}", "make a decision for me",
    "make a plan for my day", "create a study timetable for me", "remember the name of that song",
    # N4c, from the spent test2's failures (allowed: test2 is development data now).
    "is it too loud to {verb}", "{verb2} and think about it", "what is the timer in {game}", "documents needed for a {thing4}",
    "{verb2} for a moment and listen", "open source {thing5}", "next time we should {verb}", "the previous {thing4} was better",
    "lock and key {thing5}", "set an example for {person}", "create a {thing5} for the world",
    "what does {verb2} mean", "time for {thing4}", "volume of {thing4}", "notes on {topic}", "music to my ears",
    "can you play a {game} with me", "let's play {game}", "play {game} with me", "write {topic} in my own words",
    # N4e, from test3's and dev-hand's false actions (both are development data now).
    "i love playing {game}", "i love {game}", "i enjoy playing {game}", "we were playing {game} all day",
    "find a way to {verb}", "help me find a way to {verb}", "how can i find time to {verb}",
    "lock in your answer", "lock in the answer", "lock screen wallpaper ideas", "lock screen ideas for my {device}",
    "go back to sleep", "go back to {place}", "i want to go back to {place}", "let's go back to {concept}",
    "that's okay", "it's okay", "that is okay with me", "okay that works",
    "write a short note to {person}", "write a note to {person}", "write a thank you note to {person}",
    "is it okay to skip {meal}", "should i skip {meal}", "skipping {meal} is bad",
    "play is important for children", "play is good for {person}", "music is important to me",
    "remember to {verb}", "remember to smile", "always remember to {verb}",
    "open minded people", "an open minded {person}", "open book exams", "the door is open",
    "i opened a new {thing4}", "my files are a mess", "my notes are messy", "the volume knob is broken",
    "i set a new record", "the timer on my {device} is broken", "i lost my {object}",
    "open the {physical}", "please open the {physical}", "can you open the {physical} for me", "close the {physical}",
    "time flies", "time flies when you are having fun", "time heals everything", "time is precious", "time is up",
    "the song stuck in my head is {w_adj}", "this song is stuck in my head", "i can't get this song out of my head",
    "the last song was {w_adj}", "that song was {w_adj}", "the previous episode was {w_adj}", "the next episode is {w_adj}",
    "time to go", "time to {verb}", "it's time to {verb}", "what a time to be alive", "time and tide wait for none",
    # N4f, from test4's false actions (test4 is development data now).
    "my {relative} plays the {instrument}", "my {relative} plays {game}", "my {relative} plays the {instrument} very well",
    "{relative} plays the {instrument} every evening", "i play the {instrument}", "i used to play the {instrument}",
    "search engines are amazing", "search engines are {w_adj}", "search engine optimisation is {w_adj}", "how do search engines work",
    # N4g: NOVA tells only the local time; the time somewhere else is a question for chat.
    "what is the time in {city}", "what time is it in {city}", "what's the time in {city} now", "time in {city}",
    "what time is it in {city} right now", "tell me the time in {city}", "what's the date in {city}",
    "can you keep a secret", "keep a secret", "keep it a secret", "keep calm", "keep it up", "keep smiling",
    "i keep forgetting things", "keep going you are doing great",
]

# N4c chat: frames around random words, random statements, arithmetic, short replies.
CHAT_FRAMES = [
    "what is {w}", "what is a {w}", "what are {w}", "explain {w}", "tell me about {w}", "how does {w} work",
    "why is {w} {w2}", "who invented {w}", "define {w}", "i like {w}", "i think {w} is {w2}", "{w} is {w2}",
    "can you help me with {w}", "what do you think about {w}", "is {w} {w2}", "how do i learn {w}", "teach me {w}",
    "the {w} was {w2}", "my {w} is {w2}", "thanks for the {w}", "what happened to the {w}", "do you know {w}",
    "give me an example of {w}", "how many {w} are there", "where does {w} come from", "summarize {w} for me",
    "what is the difference between {w} and {w2}", "i am worried about {w}", "is it true that {w} is {w2}",
    "compare {w} and {w2}", "what is the opposite of {w}", "how do you say {w} in hindi", "spell {w}",
]
SHORT_CHAT = ("ok|sure|nice|great|bye|see you later|good job|no thanks|maybe later|alright then|sounds good|i see|really"
              "|wow|interesting|haha|lol|nothing|forget it|many thanks|thanks buddy|thank you nova|cheers"
              "|good one|well done|not now|what|why|how come|is that so|oh no|oops|hello there|hi|hey nova|yo"
              "|good morning to you|have a nice day|take care|i'm fine|i am good|not bad|so so|i'm tired|i'm hungry").split("|")

# N4g: statements that merely contain a command word. v5's false actions on
# test5 were statements, not requests ("I remember my first day at school" ->
# memory.save, "search algorithms are interesting" -> files.find), and its chat
# had few sentences that start with or hold a command word and then go on as a
# statement. These frames put each command word into a statement with random
# words around it: first person and third person reports, the word as a noun
# phrase that is the subject of "is/are/was", and gerunds.
COMMAND_VERBS = {  # present form, past form
    "remember": "remembered", "find": "found", "search": "searched", "open": "opened", "play": "played",
    "lock": "locked", "note": "noted", "save": "saved", "start": "started", "launch": "launched",
    "run": "ran", "pause": "paused", "skip": "skipped", "listen to": "listened to", "make": "made",
    "create": "created", "write": "wrote", "set": "set", "show": "showed", "mute": "muted", "keep": "kept",
    "load": "loaded", "locate": "located", "put on": "put on", "turn up": "turned up", "turn down": "turned down",
}
GERUNDS = ("remembering", "finding", "searching", "opening", "playing", "locking", "saving", "starting",
           "running", "skipping", "listening to", "making", "creating", "writing", "setting", "showing",
           "launching", "noting", "taking notes", "keeping")
# Not "note": "note X is Y" is a memory.save request ("note my exam is on monday").
COMMAND_NOUNS = ("search", "play", "music", "song", "songs", "file", "files", "document", "documents", "pdf",
                 "folder", "notes", "timer", "time", "lock", "screen", "volume", "sound", "app", "apps",
                 "photo", "photos", "next", "previous", "launch", "open", "memory", "playlist", "alarm", "reminder")
SUBJECTS = ("i", "we", "they", "people", "my friend", "my sister", "my brother", "my mom", "my dad", "she", "he",
            "our teacher", "my teacher", "everyone", "nobody", "my roommate", "the kids")
BE = ("is", "are", "was", "were", "is so", "are so", "was really", "seems", "looks", "can be", "will be")


def told(rng: random.Random) -> str:
    """What a statement is about: random words, or words like a real note or file
    (test5's "I remember my first day at school" reads like a note, and v6 run 3,
    with random words only here, still saved it as one)."""
    roll = rng.random()
    if roll < 0.4:
        return filler(rng, 1, 5, borrow=True)
    if roll < 0.6:
        return rng.choice(NOTES).lower()
    det = rng.choice(["my", "the", "a", "our", "his", "her", "that", "an old", "my old", "some"])
    if roll < 0.8:
        return f"{det} {rng.choice(QUERIES)}"
    return f"{det} {filler(rng, 1, 2)}"


def statement_line(rng: random.Random) -> str:
    present = rng.choice(sorted(COMMAND_VERBS))
    past = COMMAND_VERBS[present]
    noun = rng.choice(COMMAND_NOUNS)
    adjective = rng.choice(FILLS["w_adj"]) if rng.random() < 0.4 else filler(rng, 1, 2)
    roll = rng.random()
    if roll < 0.14:  # "what is a text file", "how do i open a jar"
        return rng.choice([f"what is a {filler(rng, 1, 1) + ' ' if rng.random() < 0.5 else ''}{noun}",
                           f"what does {noun} mean", f"how do i {present} {filler(rng, 1, 3)}",
                           f"how does a {noun} work", f"why do people {present} {filler(rng, 1, 3)}",
                           f"what is the best {noun} {filler(rng, 1, 2)}", f"is it hard to {present} {filler(rng, 1, 3)}"])
    roll = rng.random()
    if roll < 0.12:  # memory notes are statements too, so "I remember ..." needs the most examples
        return f"{rng.choice(['i', 'i still', 'i can', 'i clearly', 'i do', 'i really', 'we', 'we all', 'i always'])} " \
               f"{rng.choice(['remember', 'remember', 'recall', 'remember when'])} {told(rng)}"
    if roll < 0.3:  # "we played it all day"
        subject = rng.choice(SUBJECTS)
        verb = present if subject in ("i", "we", "they", "people") and rng.random() < 0.5 else past
        return f"{subject} {verb} {told(rng)}"
    if roll < 0.32:  # "my sister remembers everything"
        third = {"search": "searches", "listen to": "listens to", "put on": "puts on", "turn up": "turns up",
                 "turn down": "turns down"}.get(present, present + "s")
        return f"{rng.choice(SUBJECTS[4:])} {third} {told(rng)}"
    if roll < 0.52:  # "search algorithms are interesting"
        return f"{noun} {filler(rng, 1, 2)} {rng.choice(BE)} {adjective}"
    if roll < 0.66:  # "my documents folder is huge"
        owner = rng.choice(["my", "the", "your", "our", "this", "that"])
        if rng.random() < 0.5:  # "the next match is on sunday"
            return f"{owner} {noun} {filler(rng, 1, 2)} {rng.choice(BE)} {adjective}"
        middle = filler(rng, 1, 1) + " " if rng.random() < 0.4 else ""
        return f"{owner} {middle}{noun} {rng.choice(BE)} {adjective}"
    if roll < 0.8:  # "playing chess is fun"
        return f"{rng.choice(GERUNDS)} {filler(rng, 1, 3)} {rng.choice(BE)} {adjective}"
    if roll < 0.9:  # "i always remember to call her", "i keep forgetting to lock the door"
        return f"{rng.choice(SUBJECTS[:4])} {rng.choice(['always', 'never', 'often', 'sometimes', 'usually', 'used to', 'forgot to', 'tried to', 'had to'])} {present} {told(rng)}"
    # "yesterday i opened the old box"
    return f"{rng.choice(['yesterday', 'last week', 'this morning', 'once', 'when i was young', 'today'])} {rng.choice(SUBJECTS[:4])} {past} {told(rng)}"


OPS = ["plus", "minus", "times", "divided by", "multiplied by", "+", "-", "*", "/"]


def chat_line(rng: random.Random) -> str:
    roll = rng.random()
    if roll < 0.45:
        frame = rng.choice(CHAT_FRAMES)
        return frame.replace("{w2}", filler(rng, 1, 2)).replace("{w}", filler(rng, 1, 3))
    if roll < 0.65:
        return filler(rng, 3, 9)
    if roll < 0.80:
        a, b = rng.randint(0, 999), rng.randint(1, 99)
        return rng.choice([f"what is {a} {rng.choice(OPS)} {b}", f"{a} {rng.choice(OPS)} {b}", f"solve {a}x + {b} = {a + b}",
                           f"calculate {a} {rng.choice(OPS)} {b}", f"is {a} a prime number", f"what is {b} percent of {a}"])
    return rng.choice(SHORT_CHAT)


FILLS = {
    "shape": ["sphere", "cylinder", "cube", "cone", "prism", "pyramid", "cuboid"],
    "shape2": ["circle", "sphere", "semicircle"],
    "device": ["phone", "laptop", "tv", "speaker", "camera"],
    "stuff": ["work", "traffic", "data", "homework"],
    "thing": ["pdf", "file", "csv file", "json file", "text file"],
    "lang": ["python", "java", "javascript", "c", "excel"],
    "place": ["bank", "library", "shop", "mall", "post office", "museum", "school"],
    "day": ["sunday", "monday", "a holiday", "diwali"],
    "object": ["coconut", "jar", "door", "window", "bottle", "locker"],
    "expr": ["x squared", "sin x", "x^2 + 3x", "2x + 5", "e to the x", "log x", "x^3"],
    "n": ["2", "3", "4", "5", "7", "10"], "m": ["12", "20", "15", "9"], "k": ["8", "11", "6"],
    "thing2": ["book", "laptop", "school", "doctor", "recipe"],
    "country": ["india", "japan", "germany", "brazil", "the uk"],
    "algo": ["binary search", "quicksort", "merge sort", "bubble sort"],
    "event": ["light take to reach earth", "it take to boil an egg", "a bus take to delhi"],
    "activity": ["boil an egg", "learn guitar", "run 5 km", "read a book"],
    "role": ["prime minister", "president", "captain", "principal"],
    "platform": ["whatsapp", "instagram", "zoom", "discord"],
    "process": ["mitosis", "photosynthesis", "the experiment", "the recipe"],
    "play": ["hamlet", "macbeth", "romeo and juliet"],
    "song": ["blank space", "photograph", "tum se hi"],  # N4b: replaced; the old values appear in test2
    "software": ["python", "git", "my printer", "a router", "vs code"],
    "period": ["day", "week", "year"],
    "concept": ["photosynthesis", "kinetic energy", "physics", "gravity", "osmosis", "the cell"],
    "concept2": ["meiosis", "speed", "mass", "diffusion"],
    "mission": ["chandrayaan 3", "apollo 11", "mangalyaan"],
    "distance": ["mile", "marathon", "5k"],
    "app": ["chrome", "spotify", "excel", "word", "vlc", "telegram", "notepad", "firefox", "zoom", "steam"],
    "app2": ["firefox", "apple music", "sheets", "docs", "whatsapp", "edge"],
    "person": ["my landlord", "the bank", "my coach", "my cousin", "the hr team", "my neighbour", "the school"],
    "topic": ["global warming", "my summer vacation", "friendship", "the internet", "honesty", "a rainy day"],
    "food": ["sandwich", "cup of tea", "pasta", "omelette", "smoothie"],
    "thing3": ["habit", "hobby", "life", "routine"],
    "verb": ["sleep", "study", "work", "focus", "relax", "travel", "cook", "read"],
    "verb2": ["pause", "stop", "wait", "skip", "hold on", "breathe"],
    "game": ["chess", "ludo", "cricket", "carrom", "monopoly", "sudoku"],
    "thing4": ["visa", "loan", "bank account", "driving licence", "admission", "job"],
    "thing5": ["license", "community", "project", "model", "idea", "theory"],
    "meal": ["breakfast", "lunch", "dinner", "a meal"],  # N4e
    "relative": ["sister", "brother", "mother", "father", "cousin", "friend", "uncle", "aunt", "son", "daughter"],  # N4f
    "instrument": ["violin", "guitar", "piano", "flute", "tabla", "drums", "sitar", "harmonium"],  # N4f
    "w_adj": ["annoying", "great", "so catchy", "too long", "boring", "amazing", "sad"],
    "city": ["london", "new york", "tokyo", "dubai", "paris", "sydney", "toronto", "singapore", "berlin", "moscow",
             "los angeles", "chicago", "beijing", "karachi", "kathmandu", "dhaka", "cairo", "nairobi"],
    "physical": ["door", "window", "gate", "jar", "bottle", "curtains", "fridge", "box", "garage door", "main door"],
}

PREFIXES = ["", "", "", "", "please ", "hey nova ", "nova ", "can you ", "could you ", "would you ",
            "can you please ", "i want to ", "go ahead and ", "ok nova ", "okay ", "pls ", "hey "]
SUFFIXES = ["", "", "", "", " please", " for me", " now", " right now", " thanks", " thank you", " pls"]
ENDINGS = ["", "", "", "?", "!", "."]
# Prefixes that read naturally only before a verb phrase (not before "what time is it").
VERB_ONLY = {"i want to ", "go ahead and ", "can you ", "could you ", "would you ", "can you please "}


def fill_slot(rng: random.Random, slot: str) -> str:
    if slot == "app":
        return rng.choice(APP_NAMES)
    random_value = rng.random() < 0.5
    if slot == "query":
        value = filler(rng, borrow=True) + rng.choice(FILE_SUFFIXES) if random_value else file_query(rng)
        roll = rng.random()
        if roll < 0.08:  # N4g: the words that open statements ("my old", "yesterday") occur in queries too
            return rng.choice(["old ", "new ", "latest ", "last year's ", "last month's ", "first ", "final "]) + value
        if roll < 0.13:
            return value + rng.choice([" from yesterday", " from last week", " from today", " from 2024", " from college"])
        return value
    if slot == "music":
        value = filler(rng, borrow=True) if random_value else rng.choice(MUSIC)
        roll = rng.random()
        if roll < 0.08:  # N4g: "a song by kishore kumar" is the query, "a song by" included
            return f"{rng.choice(['a song', 'songs', 'some songs', 'the song', 'something', 'anything', 'music'])} by {value}"
        if roll < 0.16:
            return value + " songs"
        return value
    if slot == "title":
        if not random_value:
            return rng.choice(TITLES)
        while True:  # N4g: a title never holds a word that ends titles
            value = filler(rng, borrow=True)
            if not set(tokens(value)) & TITLE_ENDS:
                return value
    if slot == "body":
        return filler(rng, 2, 7, borrow=True) if random_value else rng.choice(BODIES)
    if slot == "num":
        return duration(rng)
    if slot == "label":
        return filler(rng, 1, 4, borrow=True) if rng.random() < 0.5 else rng.choice(LABELS)
    if slot == "text":
        if rng.random() < 0.15:  # N4g: notes in the first person ("remember that i kept the keys on the shelf")
            verb = rng.choice(["kept", "left", "parked", "put", "lent", "paid", "booked", "gave", "owe", "promised",
                               "need", "have", "hid", "moved", "sent", "ordered"])
            return f"{rng.choice(['i', 'i', 'we'])} {verb} {told(rng)}"
        if rng.random() < 0.12:  # N4f: notes that end in a number ("the locker code is 2580")
            kind = rng.choice(["code", "pin", "number", "room number", "seat number", "combination"])
            return f"{rng.choice(['the', 'my', 'our'])} {filler(rng, 1, 2)} {kind} is {rng.randint(1, 99999)}"
        return filler(rng, 2, 9, borrow=True) if rng.random() < 0.5 else rng.choice(NOTES)
    raise KeyError(slot)


PART = re.compile(r"\{(app|query|num|label|text|music|title|body)\}")
# The tag a slot is written with: a song is a query, a document body is text.
SLOT_TAG = {"music": "query", "body": "text"}


def render(rng: random.Random, template: str) -> tuple[str, list[str]]:
    """Fill a template; return the text and one BIO tag per shared-rule token."""
    pieces: list[tuple[str, str | None]] = []
    position = 0
    for match in PART.finditer(template):
        pieces.append((template[position:match.start()], None))
        pieces.append((fill_slot(rng, match.group(1)), match.group(1)))
        position = match.end()
    pieces.append((template[position:], None))
    text = "".join(piece for piece, _ in pieces)
    tags: list[str] = []
    for piece, slot in pieces:
        for index, _ in enumerate(tokens(piece)):
            tags.append("O" if slot is None else ("B-" if index == 0 else "I-") + SLOT_TAG.get(slot, slot))
    if len(tags) != len(tokens(text)):
        raise ValueError(f"template pieces do not tokenize independently: {template!r} -> {text!r}")
    return text, tags


def fill_free(rng: random.Random, template: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: rng.choice(FILLS[m.group(1)]), template)


def typo(rng: random.Random, text: str) -> str:
    """One keyboard slip inside a word of 4+ letters, never changing the token count."""
    words = [m for m in re.finditer(r"[A-Za-z]{4,}", text)]
    if not words:
        return text
    word = rng.choice(words)
    w = word.group(0)
    i = rng.randrange(1, len(w) - 1)
    kind = rng.randrange(3)
    if kind == 0:
        w = w[:i] + w[i + 1] + w[i] + w[i + 2:]
    elif kind == 1:
        w = w[:i] + w[i + 1:]
    else:
        w = w[:i] + w[i] + w[i:]
    return text[:word.start()] + w + text[word.end():]


# N4g: a place or a reason after the command, outside every slot. test5 missed
# "open telegram on my computer", "start obs so i can record" and "lock the
# screen, i'm going out": v5 never saw a command followed by more words. Only
# commands with no free-text slot at the end get them: words after a song or
# file name would teach the tagger to leave the last words of a name outside it
# (an earlier v6 run, with clauses after songs, cut "calm study music" to
# "calm"), and a reason with a verb ("i'm going to sleep") taught one run that
# "I am going to sleep now" is a pause command. The runtime's frame rule
# (FRAME_WORDS in novacore/src/novacore/intent.py) is built from these words too.
CLAUSES = ["i'm going out", "i'm leaving", "i'll be back soon", "i'm stepping out", "i'm heading out",
           "i'll be right back"]
REASONS = ["so i can record", "so i can work", "so i can study", "so i can write", "so i can listen"]
PLACES = [" on my computer", " on my laptop", " on the pc", " on this computer", " on my desktop", " on the laptop"]
PLACE_INTENTS = {"apps.open", "volume.up", "volume.down", "volume.mute", "system.lock", "time.now"}


def context(rng: random.Random, intent: str) -> str:
    if rng.random() >= 0.12:
        return ""
    if intent in PLACE_INTENTS and rng.random() < 0.4:
        return rng.choice(PLACES)
    if intent in ("system.lock", "media.play_pause"):
        return rng.choice([", ", " "]) + rng.choice(CLAUSES)
    if intent == "apps.open":
        return rng.choice([", ", " "]) + rng.choice(REASONS)
    return ""


MEDIA_SUFFIXES = [" a little", " a bit", " a little bit", " for a second", " for a moment"]  # N4e


def frame_words() -> list[str]:
    """N4g: every word an action line holds outside its slots (templates, prefixes,
    suffixes, places, clauses; typos aside). The runtime's FRAME_WORDS must equal
    this list; novacore/tests/test_intent.py checks that they do."""
    found: set[str] = set()
    for lines in TEMPLATES.values():
        for line in lines:
            found.update(tokens(PART.sub(" ", line)))
    for part in PREFIXES + SUFFIXES + ENDINGS + MEDIA_SUFFIXES + PLACES + CLAUSES + REASONS:
        found.update(tokens(part))
    return sorted(found)


def decorate(rng: random.Random, text: str, tags: list[str], intent: str) -> tuple[str, list[str]]:
    text = text + context(rng, intent)
    tags = tags + ["O"] * (len(tokens(text)) - len(tags))
    prefix = rng.choice(PREFIXES)
    if intent in {"time.now", "chat"} and prefix in VERB_ONLY:
        prefix = ""
    suffix = rng.choice(SUFFIXES) if intent != "chat" else rng.choice(["", "", "", " please", " nova"])
    if intent.startswith(("media.", "volume.")) and rng.random() < 0.2:  # N4e
        suffix = rng.choice(MEDIA_SUFFIXES) + suffix
    ending = rng.choice(ENDINGS)
    full = prefix + text + suffix + ending
    full_tags = ["O"] * len(tokens(prefix)) + tags + ["O"] * len(tokens(suffix + ending))
    roll = rng.random()
    if roll < 0.15:
        full = full.capitalize()
    elif roll < 0.18:
        full = full.upper()
    elif roll < 0.25:
        full = full.title()
    if rng.random() < 0.06:
        full = typo(rng, full)
    if len(tokens(full)) != len(full_tags):
        raise ValueError(f"decoration changed the token count: {full!r}")
    return full, full_tags


def _hand_written_lines() -> set[str]:
    """N4f: every line of the hand-written sets (intent test and dev sets and the
    novacore command eval). A generated line with the same tokens as one of them (case and punctuation
    ignored: "launch steam?" is "launch steam") is dropped, so
    no hand-written line is ever trained on (novacore/tests/test_eval.py checks
    the eval set; N4e let "go back one track" and "open the door" through)."""
    lines: set[str] = set()
    paths = sorted(OUT.glob("*.jsonl")) + [OUT.parent.parent / "novacore" / "eval" / "commands.jsonl"]
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                lines.add(" ".join(tokens(json.loads(line)["text"])))
    return lines


HAND_WRITTEN = _hand_written_lines()


def examples(rng: random.Random, count: int) -> list[tuple[str, str, list[str]]]:
    # Share of each kind (N4c): 44% chat (fixed, hard negatives, framed and random), N4g: 8% statements, the rest the actions.
    out: list[tuple[str, str, list[str]]] = []
    action_intents = [name for name in INTENTS if name != "chat"]
    for _ in range(count):
        roll = rng.random()
        if roll < 0.12:
            text, intent = rng.choice(CHAT_FIXED).strip(), "chat"
            tags = ["O"] * len(tokens(text))
        elif roll < 0.26:
            text, intent = fill_free(rng, rng.choice(HARD_NEGATIVE_TEMPLATES)), "chat"
            tags = ["O"] * len(tokens(text))
        elif roll < 0.44:
            text, intent = chat_line(rng), "chat"
            tags = ["O"] * len(tokens(text))
        elif roll < 0.52:  # N4g: 8% statements holding a command word (the actions' share falls from 56% to 48%)
            text, intent = statement_line(rng), "chat"
            tags = ["O"] * len(tokens(text))
        else:
            intent = rng.choice(action_intents)
            text, tags = render(rng, rng.choice(TEMPLATES[intent]))
        if not tokens(text):
            continue
        text, tags = decorate(rng, text, tags, intent)
        if " ".join(tokens(text)) in HAND_WRITTEN:
            continue
        out.append((intent, text, tags))
    return out


def write(path: Path, rows: list[tuple[str, str, list[str]]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for intent, text, tags in rows:
            assert "\t" not in text and "\n" not in text
            handle.write(f"{intent}\t{text}\t{' '.join(tags)}\n")


def main() -> None:
    # N4g: 90,000 generated lines (60,000 in N4f); runs with 60,000, 90,000 and
    # 120,000 lines are compared in docs/logs/n4g-evidence.log.
    write(OUT / "train.tsv", examples(random.Random(20261031), 90_000))
    write(OUT / "dev.tsv", examples(random.Random(31102026), 3_000))


if __name__ == "__main__":
    main()
