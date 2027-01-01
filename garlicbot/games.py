"""Names of games the way members write them: "gta 6", "gtavi", "spiderman", "bo3".

The title search of GarlicSaves is a plain text search ("%" stands for anything) that
stops after 20 titles, PS4 first. So short names are written out, 6 is also searched as
VI, and a series with many games is searched in parts.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher, get_close_matches

ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10",
         "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16"}
TO_ROMAN = {number: roman for roman, number in ROMAN.items()}
ROMAN_END = re.compile(r"([a-z]{2,}?)(xvi|xv|xiv|xiii|xii|xi|ix|x|viii|vii|vi|iv|v|iii|ii)")

# Only at the start of what was written. A number may be attached: "gta6". One game per line, more meanings with "|".
SHORT_NAMES = {short: names.split("|") for short, names in (line.strip().split(" = ") for line in """
    ac = assassins creed
    aot = attack on titan
    aw = alan wake|call of duty advanced warfare
    bb = bloodborne
    bf = battlefield
    bg = baldurs gate
    bl = borderlands
    black ops = call of duty black ops
    blops = call of duty black ops
    bmw = black myth wukong
    bo = call of duty black ops
    cb = crash bandicoot
    cod = call of duty
    cold war = call of duty black ops cold war
    cp = cyberpunk
    cs = cities skylines
    ctr = crash team racing
    cw = call of duty black ops cold war
    db = dragon ball
    dbd = dead by daylight
    dbfz = dragon ball fighterz
    dbh = detroit become human
    dbxv = dragon ball xenoverse
    dbz = dragon ball z
    dd = dragons dogma
    des = demons souls
    dg = days gone
    di = dead island
    dl = dying light
    dmc = devil may cry
    dq = dragon quest
    ds = dark souls|death stranding|dead space
    dw = dynasty warriors
    eafc = ea sports fc
    er = elden ring
    eso = the elder scrolls online
    fc = far cry|ea sports fc
    ff = final fantasy
    fh = forza horizon
    fnaf = five nights at freddys
    fo = fallout
    fs = farming simulator
    gg = guilty gear
    got = ghost of tsushima
    gow = god of war
    goy = ghost of yotei
    gr = ghost recon
    grb = ghost recon breakpoint
    grw = ghost recon wildlands
    gt = gran turismo
    gta = grand theft auto
    hd = helldivers
    hfw = horizon forbidden west
    hk = hollow knight
    hl = hogwarts legacy
    hll = hell let loose
    hm = hitman|hotline miami
    hzd = horizon zero dawn
    itt = it takes two
    iw = call of duty infinite warfare
    jc = just cause
    jfo = star wars jedi fallen order
    jjk = jujutsu kaisen
    js = star wars jedi survivor
    jwe = jurassic world evolution
    kcd = kingdom come deliverance
    kf = killing floor
    kh = kingdom hearts
    kz = killzone
    la noire = l a noire
    lad = like a dragon
    lbp = littlebigplanet
    lis = life is strange
    lotf = lords of the fallen
    lotr = lord of the rings
    lou = the last of us
    mc = minecraft
    me = mass effect
    mgr = metal gear rising
    mgs = metal gear solid
    mh = monster hunter
    mhr = monster hunter rise
    mhw = monster hunter world|monster hunter wilds
    mk = mortal kombat
    modern warfare = call of duty modern warfare
    mvc = marvel vs capcom
    mw = call of duty modern warfare
    mwr = call of duty modern warfare remastered
    nfs = need for speed
    ng = ninja gaiden
    nms = no mans sky
    ns = naruto shippuden
    op = one piece
    ow = overwatch|the outer worlds
    p3 = persona 3
    p3r = persona 3 reload
    p4 = persona 4
    p4g = persona 4 golden
    p5 = persona 5
    p5r = persona 5 royal
    p5s = persona 5 strikers
    poe = path of exile
    pop = prince of persia
    pvz = plants vs zombies
    r6 = rainbow six siege
    rc = ratchet clank
    rdr = red dead redemption
    re = resident evil
    rl = rocket league
    rnc = ratchet clank
    rotr = rise of the tomb raider
    sb = stellar blade
    sc = soulcalibur
    sdv = stardew valley
    sf = street fighter
    sh = silent hill
    sm = spider man
    smm = spider man miles morales
    sot = sea of thieves
    sotc = shadow of the colossus
    sottr = shadow of the tomb raider
    spiderman = spider man
    sr = saints row
    ss = suicide squad
    sv = stardew valley
    sw = star wars
    swbf = star wars battlefront
    tc = the crew
    tdu = test drive unlimited
    tes = the elder scrolls
    tf = titanfall
    tlg = the last guardian
    tlou = the last of us
    tr = tomb raider
    ts = the sims
    ttw = tiny tinas wonderlands
    tw = the witcher
    twd = the walking dead
    uc = uncharted
    ud = until dawn
    wd = watch dogs
    ww2 = call of duty wwii
    wz = call of duty warzone
    yk = yakuza kiwami
""".strip().splitlines())}
# Other names worth correcting: "minecarft", "hogwartslegacy".
POPULAR = ("minecraft", "fortnite", "hogwarts legacy", "cyberpunk 2077", "skyrim", "fallout", "sekiro", "nioh", "returnal",
           "subnautica", "terraria", "tekken", "injustice", "madden nfl", "nba 2k", "wwe 2k", "gotham knights", "batman arkham knight",
           "infamous second son", "a plague tale", "lies of p", "wolfenstein", "doom eternal", "metro exodus", "cuphead", "hades",
           "the forest", "rust", "payday", "sniper elite", "euro truck", "snowrunner", "mafia", "sleeping dogs", "jurassic world",
           "octopath traveler", "nier automata", "nier replicant", "palworld", "schedule", "bully", "max payne", "ready or not",
           "kingdom come deliverance", "clair obscur expedition", "wuchang", "stellar blade", "astro bot", "gang beasts")

# Games of a long series that have a name instead of a number.
SERIES = {
    "call of duty": ("black ops 6", "black ops 7", "black ops cold war", "modern warfare", "modern warfare 2", "modern warfare 3",
                     "vanguard", "wwii", "ghosts", "infinite warfare", "advanced warfare"),
    "assassins creed": ("valhalla", "mirage", "shadows", "odyssey", "origins", "black flag", "unity", "syndicate", "rogue", "ezio"),
    "grand theft auto": ("san andreas", "vice city", "trilogy"),
}
NUMBERS = ("2", "3", "4", "5", "6", "7")
_KNOWN = [name.split() for name in dict.fromkeys(
    (*(full for names in SHORT_NAMES.values() for full in names), *SERIES, *POPULAR))]
_TOGETHER = {"".join(name): name for name in _KNOWN}
_WORDS = sorted({word for name in _KNOWN for word in name if len(word) > 3})


def _letters(text: str) -> str:
    text = re.sub(r"[™®©'’‘`´]", "", text)
    text = unicodedata.normalize("NFKD", text).casefold()
    return "".join(char for char in text if not unicodedata.combining(char))


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", _letters(text))


def names(text: str) -> list[list[str]]:
    """What was meant, as words: "gta 6" is ["grand", "theft", "auto", "6"]. Some short names have two meanings."""
    given = words(text)[:12]
    if not given:
        return []
    first = given[0]
    if first not in SHORT_NAMES:
        attached = re.fullmatch(r"([a-z]+?)(\d+)", first) or ROMAN_END.fullmatch(first)
        if attached and attached[1] in SHORT_NAMES:
            given[:1] = attached.groups()
    for count in (2, 1):
        if full := SHORT_NAMES.get(" ".join(given[:count])):
            inner = names(" ".join(given[count:]))  # "cod bo3" is one game
            return [next((more for more in inner if more[:len(name.split())] == name.split()), name.split() + given[count:])
                    for name in full]
    return [given]


def _number(word: str) -> str | None:
    return word if word.isdecimal() else ROMAN.get(word)


def _pattern(name: list[str], roman: bool, strict: bool) -> str:
    text = ""
    for word in name:
        number = _number(word)
        if number:
            part = TO_ROMAN.get(number, number) if roman else number
        else:
            part = re.sub(r"(?<=[^\W\d_])(?=\d)", "%", word)  # "fifa23" is "FIFA 23"
            if len(word) > 3 and word.endswith("s"):
                part = part[:-1] + "%s"  # "assassins" is "Assassin's"
        # Right before a number only a space, or "auto%vi" would also find "Auto: Vice City".
        text += ((" " if number and strict else "%") if text else "") + part
    return text


def patterns(name: list[str], strict: bool = True) -> list[str]:
    """Texts for the title search, with the number as 6 and as VI."""
    return list(dict.fromkeys(_pattern(name, roman, strict) for roman in (False, True)))


def parts(name: list[str]) -> list[list[str]]:
    """The games of a series one by one, when there are too many for one search."""
    if any(_number(word) for word in name):
        return []
    return [name + extra.split() for extra in (*NUMBERS, *SERIES.get(" ".join(name), ()))]


def is_series(name: list[str]) -> bool:
    return " ".join(name) in SERIES or any(" ".join(name) in full for full in SHORT_NAMES.values())


def matches(title: str, name: list[str]) -> bool:
    """Every word is in the title. Numbers must be the same number, other words may be unfinished."""
    found = words(title)
    numbers, together = {_number(word) for word in found}, "".join(found)
    return all(_number(word) in numbers if _number(word) else word in together for word in name)


def joined(name: list[str]) -> str:
    """The same text for VI and 6."""
    return " ".join(_number(word) or word for word in name)


def key(text: str) -> str:
    """The same text for every way to write a name."""
    return "|".join(joined(name) for name in names(text))


# When there is nothing with exactly that name ---------------------------------

def guesses(text: str) -> list[list[list[str]]]:
    """Other things a member may have meant, the best guess first."""
    given = words(text)[:12]
    meant = names(text)
    tries = [[given]]  # a short name can also be the real name
    attached = re.fullmatch(r"(\D+?)(\d*)", "".join(given))
    if attached and len(attached[1]) > 4:  # "eldenring", "spidermn 2"
        for close in get_close_matches(attached[1], _TOGETHER, 1, 0.85):
            tries.append([_TOGETHER[close] + [number for number in (attached[2],) if number]])
    corrected = []
    for name in meant:
        fixed = []
        for word in name:
            close = [] if len(word) < 4 or word in _WORDS or _number(word) else get_close_matches(word, _WORDS, 1, 0.75)
            fixed.append(close[0] if close else word)
        corrected.append(fixed)
    tries.append(corrected)
    tries.append([[word for word in name if not _number(word)] for name in corrected])  # the series
    tries += [[name[:-1]] for name in corrected if len(name) > 2]
    tries += [[[max(name, key=len)]] for name in corrected if len(name) > 1]
    seen, unique = [meant], []
    for guess in tries:
        guess = [name for name in guess if sum(map(len, name)) > 2]
        if guess and guess not in seen:
            seen.append(guess)
            unique.append(guess)
    return unique


def similar(title: str, text: str) -> float:
    """How close a title is to what was written, from 0 to 1."""
    found = key(title).split()
    starts = [" ".join(found[start:]) for start in range(min(len(found), 4))]  # "Marvel's" or "The" in front don't count
    wanted = [joined(name) for name in names(text)]
    return max((SequenceMatcher(None, start[:len(name) + 4], name).ratio() for start in starts for name in wanted), default=0)
