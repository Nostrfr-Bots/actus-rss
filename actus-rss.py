#!/usr/bin/env python3
"""actus-rss : publie sur Nostr les nouveaux articles de flux RSS/Atom.

Des groupes de flux, chacun publié sur un compte Nostr (plusieurs groupes peuvent partager un compte).

Utilisation :
  python actus-rss.py            -> publie les nouveaux articles de chaque groupe
  python actus-rss.py --genkey   -> génère une nouvelle paire de clés (à faire sur ton ordi)
  python actus-rss.py --apercu   -> affiche les notes qui seraient publiées, sans rien envoyer
  python actus-rss.py --analyse  -> liste tous les articles des flux (adresse, type), pour choisir des filtres
  python actus-rss.py --preparer -> indique au workflow s'il faut publier, et pour quels groupes
  python actus-rss.py --compte X -> traite un seul groupe (clé de son compte Nostr dans NOSTR_NSEC)

Fichiers :
  feeds.txt     une ligne par flux : adresse-du-flux groupe emoji #hashtags
  nostr.txt     comptes Nostr et compte de chaque groupe (facultatif)
  relays.txt    relais de publication, communs à tous les groupes
  settings.txt  fréquence de publication
  filtres.txt   règles d'exclusion et d'inclusion des articles
  state.json    articles déjà vus (créé et mis à jour automatiquement)

Clés : le compte Nostr « rfi » lit sa clé dans le secret GitHub NOSTR_NSEC_RFI.
Sans nostr.txt, chaque groupe publie sur le compte Nostr de même nom.
"""
import asyncio
import hashlib
import html
import json
import os
import re
import secrets
import sys
import time
import unicodedata
from pathlib import Path
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

# ---------------------------------------------------------------- réglages
MAX_CATEGORIES = 3     # hashtags tirés des catégories de l'article (« categories=non » sur un flux pour les retirer)
KEEP_SEEN = 500        # ids mémorisés par flux
BASE = Path(__file__).resolve().parent
FEEDS_FILE = BASE / "feeds.txt"
SETTINGS_FILE = BASE / "settings.txt"
RELAYS_FILE = BASE / "relays.txt"
FILTERS_FILE = BASE / "filtres.txt"
STATE_FILE = BASE / "state.json"
NOSTR_FILE = BASE / "nostr.txt"
EXCLUS_FILE = BASE / "exclus.json"   # journal des articles écartés (affiché par la page d'administration)
JOURNAL_JOURS = 7                    # durée de conservation du journal
JOURNAL_MAX = 300                    # entrées gardées au plus par compte
# Noms présentés aux sites des flux, essayés dans l'ordre : certains sites (20 Minutes)
# n'acceptent que le premier format, d'autres (France 24) que le second.
USER_AGENTS = [
    "Mozilla/5.0 (compatible; actus-rss/1.0; lecteur RSS pour Nostr)",
    "actus-rss (bot Nostr d'actualités)",
]


def fetch_feed(url):
    """Lit un flux ; si le site le refuse ou le renvoie vide, réessaie avec l'autre nom."""
    import feedparser
    parsed = None
    for agent in USER_AGENTS:
        parsed = feedparser.parse(url, agent=agent)
        if parsed.entries:
            break
    return parsed


# Annuaires de relais : on y envoie aussi la liste des relais de chaque compte,
# pour que les applis trouvent où lire ses notes.
INDEX_RELAYS = ["wss://purplepag.es"]


CADENCE_WORKFLOW = 10   # le workflow se lance toutes les 10 minutes


def load_settings():
    """settings.txt : « frequence: 20 » (minutes entre deux publications, multiple de 10).
    La ligne « jeton_expire: AAAA-MM-JJ » sert seulement à la page d'administration."""
    settings = {}
    for num, line in enumerate(SETTINGS_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        key, _, value = (part.strip() for part in line.partition(":"))
        if key.lower() == "jeton_expire":
            continue  # date d'expiration du jeton, utilisée seulement par la page d'administration
        if key.lower().replace("é", "e") != "frequence":
            sys.exit(f"settings.txt ligne {num} : réglage inconnu « {key} »")
        if not value.isdigit() or int(value) < CADENCE_WORKFLOW or int(value) % CADENCE_WORKFLOW:
            sys.exit(f"settings.txt ligne {num} : fréquence « {value} » invalide "
                     f"(multiple de {CADENCE_WORKFLOW} minutes attendu)")
        settings["frequence"] = int(value)
    if "frequence" not in settings:
        sys.exit("settings.txt : ligne « frequence: … » manquante")
    return settings


def current_slot(frequence, now=None):
    """Numéro du créneau de publication en cours (change toutes les « frequence » minutes)."""
    return int((time.time() if now is None else now) // (frequence * 60))


def is_due(state, settings, now=None):
    """Vrai si aucun lancement n'a encore publié dans le créneau en cours."""
    return state.get("_dernier_creneau") != [settings["frequence"], current_slot(settings["frequence"], now)]


def load_relays():
    """relays.txt : une adresse wss:// par ligne (# = ligne ignorée)."""
    relays = []
    for num, line in enumerate(RELAYS_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = line.split("#")[0].strip()
        if not line:
            continue
        if not re.match(r"^wss?://\S+$", line):
            sys.exit(f"relays.txt ligne {num} : adresse invalide « {line} » (doit commencer par wss://)")
        relays.append(line.rstrip("/"))
    if not relays:
        sys.exit("relays.txt ne contient aucun relais.")
    return relays

# ------------------------------------------------- Schnorr BIP340 (secp256k1)
P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if a[0] == b[0] and a[1] != b[1]:
        return None
    if a == b:
        lam = 3 * a[0] * a[0] * pow(2 * a[1], P - 2, P) % P
    else:
        lam = (b[1] - a[1]) * pow(b[0] - a[0], P - 2, P) % P
    x = (lam * lam - a[0] - b[0]) % P
    return (x, (lam * (a[0] - x) - a[1]) % P)


def _mul(pt, k):
    r = None
    while k:
        if k & 1:
            r = _add(r, pt)
        pt = _add(pt, pt)
        k >>= 1
    return r


def _th(tag, msg):
    t = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(t + t + msg).digest()


def _b(x):
    return x.to_bytes(32, "big")


def pubkey(sk):
    return _b(_mul(G, sk)[0])


def sign(msg, sk, aux=None):
    pt = _mul(G, sk)
    d = sk if pt[1] % 2 == 0 else N - sk
    aux = secrets.token_bytes(32) if aux is None else aux
    t = _b(d ^ int.from_bytes(_th("BIP0340/aux", aux), "big"))
    k0 = int.from_bytes(_th("BIP0340/nonce", t + _b(pt[0]) + msg), "big") % N
    r = _mul(G, k0)
    k = k0 if r[1] % 2 == 0 else N - k0
    e = int.from_bytes(_th("BIP0340/challenge", _b(r[0]) + _b(pt[0]) + msg), "big") % N
    return _b(r[0]) + _b((k + e * d) % N)


# ------------------------------------------------------------- bech32 (nsec)
CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def _hrp_expand(hrp):
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _convert(data, frm, to, pad):
    acc = bits = 0
    out = []
    for v in data:
        acc = (acc << frm) | v
        bits += frm
        while bits >= to:
            bits -= to
            out.append((acc >> bits) & ((1 << to) - 1))
    if pad and bits:
        out.append((acc << (to - bits)) & ((1 << to) - 1))
    return out


def bech32_encode(hrp, raw):
    data = _convert(raw, 8, 5, True)
    pm = _polymod(_hrp_expand(hrp) + data + [0] * 6) ^ 1
    return hrp + "1" + "".join(CHARSET[d] for d in data + [(pm >> 5 * (5 - i)) & 31 for i in range(6)])


def load_secret(text):
    text = text.strip().lower()
    if text.startswith("nsec1"):
        data = [CHARSET.find(c) for c in text[5:]]
        if -1 in data or _polymod(_hrp_expand("nsec") + data) != 1:
            sys.exit("Clé nsec invalide (somme de contrôle).")
        raw = bytes(_convert(data[:-6], 5, 8, False))
    else:
        raw = bytes.fromhex(text)
    sk = int.from_bytes(raw, "big")
    if len(raw) != 32 or not 0 < sk < N:
        sys.exit("Clé privée invalide.")
    return sk


# ------------------------------------------------------------------- Nostr
def make_event(sk, content, tags, created, kind=1):
    pub = pubkey(sk).hex()
    serial = json.dumps([0, pub, created, kind, tags, content],
                        separators=(",", ":"), ensure_ascii=False)
    eid = hashlib.sha256(serial.encode()).digest()
    return {"id": eid.hex(), "pubkey": pub, "created_at": created, "kind": kind,
            "tags": tags, "content": content, "sig": sign(eid, sk).hex()}


async def send_to_relay(url, events):
    """Envoie les événements à un relais ; renvoie les ids acceptés."""
    import websockets
    ok = set()
    try:
        async with websockets.connect(url, open_timeout=10, close_timeout=5) as ws:
            for ev in events:
                await ws.send(json.dumps(["EVENT", ev], ensure_ascii=False))
            pending = {ev["id"] for ev in events}
            deadline = time.monotonic() + 15
            while pending and time.monotonic() < deadline:
                try:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
                except asyncio.TimeoutError:
                    break
                if msg[0] == "OK" and msg[1] in pending:
                    pending.discard(msg[1])
                    if msg[2]:
                        ok.add(msg[1])
                    else:
                        print(color(f"  {url} a refusé : {msg[3] if len(msg) > 3 else ''}", RED))
    except Exception as exc:  # relais injoignable : on continue avec les autres
        print(color(f"  {url} : erreur {exc!r}", RED))
    print(color(f"  {url} : {len(ok)}/{len(events)} accepté(s)", GREEN if ok else RED))
    return ok


async def publish(events, relays, details=None):
    """Envoie à tous les relais ; renvoie les ids acceptés par au moins un relais.
    details (dict facultatif) reçoit, pour chaque relais, les ids qu'il a acceptés."""
    results = await asyncio.gather(*(send_to_relay(r, events) for r in relays))
    if details is not None:
        details.update(zip(relays, results))
    return set().union(*results) if results else set()


# ------------------------------------------------------------ journal des articles écartés
def journal_entry(e, feed_url, motif, regle=""):
    """Une ligne du journal : motif = filtre, selection (hors sélection) ou doublon."""
    return {"t": int(time.time()), "flux": feed_url, "titre": clean_text(e.get("title"))[:200],
            "lien": clean_link((e.get("link") or "").strip()), "motif": motif, "regle": regle}


def rename_journal(moved):
    """Groupes renommés : leur journal suit le nouveau nom. Sans effet bloquant en cas d'erreur."""
    if not moved or not EXCLUS_FILE.exists():
        return
    try:
        journal = json.loads(EXCLUS_FILE.read_text(encoding="utf-8"))
        for old, new in moved:
            if old in journal:
                journal[new] = (journal.get(new, []) + journal.pop(old))[:JOURNAL_MAX]
        EXCLUS_FILE.write_text(json.dumps(journal, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as err:  # noqa: BLE001 - le journal est secondaire
        print(color(f"journal des articles écartés non déplacé : {err}", YELLOW))


def save_journal(new_entries):
    """Ajoute les entrées de ce lancement à exclus.json ({compte: [entrées, la plus récente d'abord]}).
    Une erreur ici ne doit jamais empêcher la publication : on prévient et on continue."""
    if not new_entries:
        return
    try:
        try:
            journal = json.loads(EXCLUS_FILE.read_text(encoding="utf-8")) if EXCLUS_FILE.exists() else {}
            if not isinstance(journal, dict):
                raise ValueError
        except ValueError:
            print(color("exclus.json illisible : journal recommencé", YELLOW))
            journal = {}
        limit = int(time.time()) - JOURNAL_JOURS * 86400
        for account, entries in new_entries.items():
            old = [x for x in journal.get(account, []) if isinstance(x, dict) and x.get("t", 0) >= limit]
            journal[account] = (entries + old)[:JOURNAL_MAX]
        for account in list(journal):  # comptes sans entrée récente : retirés
            journal[account] = [x for x in journal[account] if isinstance(x, dict) and x.get("t", 0) >= limit]
            if not journal[account]:
                del journal[account]
        EXCLUS_FILE.write_text(json.dumps(journal, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as err:  # noqa: BLE001 - le journal est secondaire
        print(color(f"journal des articles écartés non enregistré : {err}", YELLOW))


# ------------------------------------------------------------ activité (affichée par la page d'administration)
JOURS_ACTIVITE = 400  # environ 13 mois : de quoi tracer 8 semaines et 12 mois dans la page


def today_paris():
    """Date du jour à l'heure de Paris (AAAA-MM-JJ)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Europe/Paris")).strftime("%Y-%m-%d")
    except Exception:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def activity_for(state, account, day):
    """Activité d'un compte : compteurs du jour, dernière note, dernier lancement, relais."""
    act = state.setdefault("_activite", {}).setdefault(account, {})
    jours = act.setdefault("jours", {})
    jours.setdefault(day, {"notes": 0, "exclus": 0, "doublons": 0, "max": 0})
    for old in sorted(jours)[:-JOURS_ACTIVITE]:  # on ne garde que les JOURS_ACTIVITE derniers jours
        del jours[old]
    return act


def relay_list_event(sk, relays, created):
    """Liste des relais du compte (NIP-65, kind 10002) : lecture et écriture."""
    return make_event(sk, "", [["r", r] for r in relays], created, kind=10002)


# ------------------------------------------------------------ configuration
ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def parse_feed_line(line):
    """« URL compte [emoji] [#hashtag ...] [max=N] [categories=non] » -> dict, ou message d'erreur (str)."""
    tokens = line.split()
    if len(tokens) < 2 or not re.match(r"^https?://\S+$", tokens[0]):
        return "format attendu « adresse-du-flux compte emoji #hashtags »"
    url, account, rest = tokens[0], tokens[1].lower(), tokens[2:]
    if not ACCOUNT_RE.match(account):
        return f"nom de compte « {tokens[1]} » invalide (lettres, chiffres, - ou _)"
    if account in RESERVED:
        return f"nom de compte « {account} » réservé aux filtres : choisis un autre nom"
    emoji, hashtags, limit, categories = "", [], None, True
    for tok in rest:
        if tok.lower().startswith("categories="):
            value = tok.split("=", 1)[1].lower()
            if value not in ("oui", "non"):
                return f"« {tok} » invalide : categories=oui ou categories=non"
            categories = value == "oui"
        elif tok.lower().startswith("max="):
            value = tok[4:]
            if not value.isdigit() or int(value) < 1:
                return f"« {tok} » invalide : max= doit être suivi d'un nombre à partir de 1"
            limit = int(value)
        elif tok.startswith("#"):
            if len(tok) > 1:
                hashtags.append(tok[1:])
        elif not re.search(r"[A-Za-z0-9]", tok):
            if emoji:
                return "un seul emoji par ligne"
            emoji = tok
        else:
            return f"« {tok} » n'est ni un emoji ni un hashtag (un hashtag commence par #)"
    return {"url": url, "account": account, "emoji": emoji, "hashtags": hashtags,
            "max": limit, "categories": categories}


def load_feeds():
    """Lit feeds.txt : une ligne par flux.

        adresse-du-flux  compte  emoji  #hashtag #hashtag  max=N  categories=non

    Tout est facultatif sauf l'adresse et le compte. max=N : articles maximum par publication.
    categories=non : pas de hashtags tirés des catégories de l'article.
    Renvoie {compte: [flux, ...]}.
    """
    accounts = {}
    for num, line in enumerate(FEEDS_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        feed = parse_feed_line(line)
        if isinstance(feed, str):
            sys.exit(f"feeds.txt ligne {num} : {feed} :\n  {line}")
        accounts.setdefault(feed["account"], []).append(feed)
    return accounts


def secret_name_for(account):
    """monde -> NOSTR_NSEC_MONDE ; france-24 -> NOSTR_NSEC_FRANCE_24"""
    return "NOSTR_NSEC_" + "".join(c if c.isalnum() else "_" for c in account.upper())


# ---------------------------------------------------------- comptes Nostr (nostr.txt)
# compte NOM               un compte Nostr (clé dans le secret NOSTR_NSEC_NOM)
# groupe G -> NOM          le groupe de flux G publie sur ce compte (« aucun » : ne publie pas)
# renommage A -> B         consigne de la page : le groupe A s'appelle désormais B (mémoire déplacée)
# reprise G ID             consigne de la page : G revient de « aucun » (articles présents mémorisés)
# client NOM -> Texte      facultatif : tag ["client", "Texte"] joint aux notes de ce compte (mention « via … »)
CLIENT_LINE_RE = re.compile(r"^client\s+(?P<compte>\S+)\s*->\s*(?P<texte>\S.*)$", re.IGNORECASE)
CLIENT_MAX = 50
NOSTR_LINE_RE = re.compile(
    r"^(?:compte\s+(?P<compte>\S+)"
    r"|groupe\s+(?P<groupe>\S+)\s*->\s*(?P<cible>\S+)"
    r"|renommage\s+(?P<ancien>\S+)\s*->\s*(?P<nouveau>\S+)"
    r"|reprise\s+(?P<repris>\S+)\s+(?P<id>\S+))$", re.IGNORECASE)


def load_nostr():
    """Lit nostr.txt (facultatif). Sans ce fichier, chaque groupe publie sur le compte de même nom."""
    cfg = {"comptes": [], "groupes": {}, "renommages": [], "reprises": [], "clients": {}}
    if not NOSTR_FILE.exists():
        return cfg
    for num, line in enumerate(NOSTR_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        c = CLIENT_LINE_RE.match(line)
        if c:
            texte = c["texte"].strip()
            if not ACCOUNT_RE.match(c["compte"].lower()) or len(texte) > CLIENT_MAX or any(ord(ch) < 32 for ch in texte):
                sys.exit(f"nostr.txt ligne {num} : format attendu « client NOM -> Texte » ({CLIENT_MAX} caractères au plus) :\n  {line}")
            cfg["clients"][c["compte"].lower()] = texte
            continue
        m = NOSTR_LINE_RE.match(line)
        names = [v.lower() for k, v in (m.groupdict().items() if m else []) if v and k != "id"]
        if not m or not all(ACCOUNT_RE.match(n) for n in names) or (m["compte"] and m["compte"].lower() == "aucun"):
            sys.exit(f"nostr.txt ligne {num} : format attendu « compte NOM », « groupe G -> NOM » "
                     f"(ou -> aucun), « renommage A -> B », « reprise G ID » ou « client NOM -> Texte » :\n  {line}")
        if m["compte"]:
            cfg["comptes"].append(m["compte"].lower())
        elif m["groupe"]:
            cible = m["cible"].lower()
            cfg["groupes"][m["groupe"].lower()] = None if cible == "aucun" else cible
        elif m["ancien"]:
            cfg["renommages"].append((m["ancien"].lower(), m["nouveau"].lower(), line))
        else:
            cfg["reprises"].append((m["repris"].lower(), line))
    return cfg


def nostr_for(group, cfg):
    """Compte Nostr du groupe : celui de nostr.txt, sinon le compte de même nom ; None = ne publie pas."""
    return cfg["groupes"].get(group, group)


def apply_instructions(state, cfg, groups, present):
    """Applique une seule fois les consignes de la page pour les groupes traités par ce lancement.
    groups : groupes de ce lancement ; present : tous les groupes de feeds.txt.
    Renvoie les renommages appliqués [(ancien, nouveau)], pour déplacer aussi le journal."""
    done = list(state.get("_consignes_faites", []))
    moved = []
    for old, new, line in cfg["renommages"]:
        # Garde-fous : l'ancien nom ne doit plus exister, le nouveau doit être un groupe de ce lancement
        if new not in groups or old in present or line in done:
            continue
        for key in [k for k in list(state) if k.startswith(old + "|")]:
            target = new + key[len(old):]
            state[target] = list(dict.fromkeys(state.get(target, []) + state.pop(key)))[:KEEP_SEEN]
        liens = state.get("_liens", {})
        if old in liens:
            liens[new] = list(dict.fromkeys(liens.get(new, []) + liens.pop(old)))[:KEEP_SEEN]
        for section in ("_activite", "_relais_declares", "_npub"):
            part = state.get(section, {})
            if old in part:
                value = part.pop(old)
                if section == "_activite" and new in part:  # le nouveau nom a déjà tourné : on additionne les jours
                    for day, counts in value.get("jours", {}).items():
                        mine = part[new].setdefault("jours", {}).setdefault(day, {})
                        for k, v in counts.items():
                            mine[k] = mine.get(k, 0) + v
                else:
                    part.setdefault(new, value)
        done.append(line)
        moved.append((old, new))
        print(color(f"[{new}] renommage appliqué : {old} -> {new} (mémoire conservée)", CYAN))
    for group, line in cfg["reprises"]:
        if group not in groups or line in done or nostr_for(group, cfg) is None:
            continue
        # Retour depuis « aucun » : la mémoire des flux est remise à zéro, donc les articles présents
        # seront mémorisés sans être publiés (comme un nouveau flux) ; liens, activité et journal restent.
        for key in [k for k in list(state) if k.startswith(group + "|")]:
            del state[key]
        done.append(line)
        print(color(f"[{group}] retour de « aucun » : articles présents mémorisés sans publication", CYAN))
    if done:  # rien n'est ajouté à la mémoire tant qu'aucune consigne n'a servi
        state["_consignes_faites"] = done[-100:]
    return moved


def prune_removed_feeds(state, feeds_by_group, cfg):
    """Efface la mémoire des articles vus (clés « groupe|adresse ») des flux qui ne sont plus dans
    feeds.txt sous ce groupe : un flux remis plus tard repart comme un nouveau flux (mémorisé sans
    publier) au lieu de republier tout ce qui est paru depuis son retrait.
    Ne touche ni aux doublons (_liens), ni à l'activité, ni au journal.
    Garde-fous : rien si feeds.txt ne contient aucun flux ; on garde la mémoire d'un ancien nom
    de groupe tant que son renommage n'a pas été appliqué (elle doit être déplacée, pas effacée)."""
    if not any(feeds_by_group.values()):
        return []
    present = {(g, f["url"]) for g, feeds in feeds_by_group.items() for f in feeds}
    done = set(state.get("_consignes_faites", []))
    pending_old = {old for old, new, line in cfg["renommages"] if line not in done}
    removed = []
    for key in [k for k in state if not k.startswith("_") and "|" in k]:
        group, url = key.split("|", 1)
        if (group, url) in present or group in pending_old:
            continue
        del state[key]
        removed.append(key)
    for key in removed:
        print(color(f"  mémoire effacée (flux retiré du groupe) : {key}", GRAY))
    return removed


# ---------------------------------------------------------- mise en forme
def entry_id(e):
    return e.get("id") or e.get("link") or e.get("title", "")


def clean_text(raw):
    """HTML -> texte simple sur une ligne."""
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def to_hashtag(word):
    """« Proche-Orient » -> « ProcheOrient », « France 24 » -> « France24 »."""
    tag = "".join(p[:1].upper() + p[1:] for p in re.split(r"[^\w]+", word or "") if p)
    return tag if 2 <= len(tag) <= 40 else None


# Paramètres de suivi publicitaire retirés des liens (utm_source, at_medium, xtor…)
TRACKING_PREFIXES = ("utm_", "at_", "mc_", "_ga", "_gl")
TRACKING_PARAMS = {"xtor", "xts", "xtref", "fbclid", "gclid", "dclid", "msclkid", "yclid", "igshid", "mkt_tok"}


def clean_link(url):
    """Retire les paramètres de suivi d'un lien, en gardant les autres paramètres."""
    parts = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith(TRACKING_PREFIXES) and k.lower() not in TRACKING_PARAMS]
    fragment = "" if parts.fragment.lower().startswith(("xtor", "utm_", "at_")) else parts.fragment
    return urlunparse(parts._replace(query=urlencode(query, safe=":/,"), fragment=fragment))


def format_note(e, feed):
    """Construit le texte de la note et ses tags Nostr.

    🇪🇺 Titre de l'article

    https://lien-vers-l-article

    #Euronews #actualites #Catégorie
    """
    title = clean_text(e.get("title"))
    link = clean_link((e.get("link") or "").strip())

    lines = [f"{feed['emoji']} {title}" if feed["emoji"] else title]

    tags = []
    if link:
        lines += ["", link]
        tags.append(["r", link])

    hashtags = list(feed["hashtags"])
    if feed["categories"]:  # catégories de l'article fournies par le média
        hashtags += [to_hashtag(t.get("term") or t.get("label")) for t in (e.get("tags") or [])[:MAX_CATEGORIES]]
    unique = []
    for h in hashtags:
        if h and h.lower() not in [u.lower() for u in unique]:
            unique.append(h)
    if unique:
        lines += ["", " ".join("#" + h for h in unique)]
        tags += [["t", h.lower()] for h in unique]

    return "\n".join(lines), tags


# ------------------------------------------------------- couleurs du journal
# Le journal de GitHub Actions affiche les couleurs ANSI et les blocs repliables (::group::).
IN_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"
USE_COLOR = (IN_ACTIONS or sys.stdout.isatty()) and not os.environ.get("NO_COLOR")
BOLD, RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN, GRAY = "1", "31", "32", "33", "34", "35", "36", "90"


def color(text, *codes):
    return f"\033[{';'.join(codes)}m{text}\033[0m" if USE_COLOR else text


def group(title):
    """Début d'un bloc repliable dans le journal de GitHub Actions."""
    print(f"::group::{title}" if IN_ACTIONS else f"\n===== {title} =====", flush=True)


def endgroup():
    if IN_ACTIONS:
        print("::endgroup::", flush=True)


# ----------------------------------------------------------------- filtres
# filtres.txt, une règle par ligne (champ : url, titre ou categorie) :
#   [compte] champ: texte          exclusion (sans compte : pour tous les flux)
#   compte seulement champ: texte  inclusion : le compte ne publie que ce qui correspond
#   compte ignorer champ: texte    règle commune désactivée pour ce compte
#   compte inclusion: oui          active les règles « seulement » du compte
FIELDS = {"url": "url", "titre": "titre", "categorie": "categorie", "categories": "categorie"}
RULE_RE = re.compile(r"^(?P<pre>[^:]*?)\s*\b(?P<champ>url|titre|cat[eé]gories?)\s*:\s*(?P<texte>.+)$", re.IGNORECASE)
SWITCH_RE = re.compile(r"^(?P<compte>[a-z0-9][a-z0-9_-]*)\s+inclusion\s*:\s*(?P<valeur>oui|non)$", re.IGNORECASE)
RESERVED = {"seulement", "ignorer", "inclusion"}  # mots interdits comme nom de compte


def normalize(text):
    """Minuscules, sans accents : « Vidéo » -> « video »."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def load_filters():
    """Lit filtres.txt (fichier facultatif). Renvoie :
    communs : exclusions pour tous les flux ; exclusions / inclusions : par compte ;
    ignorer : par compte, les règles communes désactivées ; inclusion : comptes qui l'ont activée."""
    filters = {"communs": [], "exclusions": {}, "inclusions": {}, "ignorer": {}, "inclusion": set()}
    if not FILTERS_FILE.exists():
        return filters
    for num, line in enumerate(FILTERS_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sw = SWITCH_RE.match(line)
        if sw:
            if sw["valeur"].lower() == "oui":
                filters["inclusion"].add(sw["compte"].lower())
            continue
        m = RULE_RE.match(line)
        pre = (m["pre"].lower().split() if m else [])
        ok = m and len(pre) <= 2 and (len(pre) < 2 or pre[1] in ("seulement", "ignorer")) \
            and not (pre and pre[0] in RESERVED)
        if not ok:
            sys.exit(f"filtres.txt ligne {num} : format attendu « [compte] url|titre|categorie: texte », "
                     f"« compte seulement … », « compte ignorer … » ou « compte inclusion: oui » :\n  {line}")
        champ = FIELDS[normalize(m["champ"])]
        rule = {"champ": champ, "texte": m["texte"].strip(), "cle": normalize(m["texte"].strip()), "regle": line}
        if not pre:
            filters["communs"].append(rule)
        elif len(pre) == 1:
            filters["exclusions"].setdefault(pre[0], []).append(rule)
        elif pre[1] == "seulement":
            filters["inclusions"].setdefault(pre[0], []).append(rule)
        else:
            filters["ignorer"].setdefault(pre[0], set()).add((champ, rule["cle"]))
    return filters


def article_fields(e):
    """Textes comparés aux règles : adresse (décodée, sans pisteurs), titre, catégories."""
    return {"url": normalize(unquote(clean_link((e.get("link") or "").strip()))),
            "titre": normalize(clean_text(e.get("title"))),
            "categorie": normalize("\n".join(t.get("term") or t.get("label") or "" for t in (e.get("tags") or [])))}


def judge(e, account, filters):
    """Décide pour un article : (raison de l'exclusion ou None, règle d'inclusion retenue ou None)."""
    text = article_fields(e)
    match = lambda r: r["cle"] in text[r["champ"]]
    included = None
    inclusions = filters["inclusions"].get(account) if account in filters["inclusion"] else None
    if inclusions:  # inclusion activée et au moins une règle : il faut en vérifier une
        included = next((r["regle"] for r in inclusions if match(r)), None)
        if not included:
            return "hors sélection", None
    ignored = filters["ignorer"].get(account, set())
    for r in filters["communs"]:
        if (r["champ"], r["cle"]) not in ignored and match(r):
            return r["regle"], included
    for r in filters["exclusions"].get(account, []):
        if match(r):
            return r["regle"], included
    return None, included


# ----------------------------------------------------------------- analyse
def content_types(e):
    """Types de contenu déclarés par le flux pour un article (image, vidéo, audio…)."""
    types = []
    for m in (e.get("media_content") or []) + (e.get("enclosures") or []):
        t = m.get("medium") or (m.get("type") or "").split("/")[0]
        if t and t not in types:
            types.append(t)
    return types


def guess_kind(e, path):
    """Indices simples (vidéo, audio/podcast, direct) pour repérer les contenus à filtrer."""
    title = clean_text(e.get("title")).lower()
    types = content_types(e)
    kinds = []
    if "video" in types or re.search(r"vid[eé]os?(/|-|$)", path):
        kinds.append("VIDÉO")
    if "audio" in types or "podcast" in path:
        kinds.append("AUDIO/PODCAST")
    if "🔴" in title or "en direct" in title or re.search(r"(^|/|-)(live|direct)(/|-|$)", path):
        kinds.append("DIRECT")
    return kinds


def analyse_feed(url, parsed, account, filters):
    """Affiche tous les articles d'un flux (dans un bloc repliable) et son résumé.

    Renvoie la liste [(article, raison de l'exclusion ou None)] pour la synthèse du compte.
    """
    entries = parsed.entries
    verdicts = [judge(e, account, filters) for e in entries]
    results = [(e, rule) for e, (rule, _) in zip(entries, verdicts)]
    nb_excl = sum(1 for _, r in results if r)
    group(f"{url} : {len(entries)} article(s), {nb_excl} exclu(s) — appuyer pour voir le détail")
    sections, kinds_count, excluded_count = Counter(), Counter(), Counter()
    for i, ((e, rule), (_, included)) in enumerate(zip(results, verdicts), 1):
        link = clean_link((e.get("link") or "").strip())
        path = unquote(urlparse(link).path)
        section = "/".join(path.strip("/").split("/")[:2]) or "(racine)"
        sections[section] += 1
        kinds = guess_kind(e, path.lower())
        kinds_count.update(kinds)
        cats = [t.get("term") or t.get("label") for t in (e.get("tags") or [])]
        mark = color("✗", RED) if rule else color("✓", GREEN)
        title = clean_text(e.get("title"))
        print(f"{mark} {i:>3}. " + (color(title, GRAY) if rule else color(title, BOLD)))
        print(f"        adresse : {color(path, BLUE)}")
        if cats:
            print(f"        catégories : {color(', '.join(c for c in cats if c), MAGENTA)}")
        types = content_types(e)
        if types:
            print(f"        contenu déclaré : {', '.join(types)}")
        if kinds:
            print("        " + color(f">>> {' + '.join(kinds)}", YELLOW))
        if included:
            print("        " + color(f"SÉLECTIONNÉ ({included})", GREEN))
        if rule:
            excluded_count[rule] += 1
            print("        " + color(f"EXCLU ({rule})", RED))
    endgroup()
    print(color(f"--- résumé {url}", BOLD, CYAN))
    print("    rubriques (début de l'adresse) : "
          + ", ".join(f"/{s} ×{n}" for s, n in sections.most_common()))
    print("    contenus repérés : "
          + (color(", ".join(f"{k} ×{n}" for k, n in kinds_count.items()), YELLOW) if kinds_count else "aucun"))
    total = sum(excluded_count.values())
    print("    exclus par les filtres : "
          + color(f"{total} sur {len(entries)}", RED if total else GREEN)
          + (" (" + ", ".join(f"{r} ×{n}" for r, n in excluded_count.most_common()) + ")" if total else ""))
    return results


def describe_filters(account, filters):
    """Rappel des règles qui s'appliquent au compte (en tête de son analyse)."""
    inclusions = filters["inclusions"].get(account, [])
    if account in filters["inclusion"]:
        print(color(f"    inclusion activée : {len(inclusions)} règle(s) « seulement »", GREEN)
              + ("" if inclusions else color(" — aucune : le compte publie tout ce qui n'est pas exclu", YELLOW)))
    elif inclusions:
        print(color(f"    {len(inclusions)} règle(s) « seulement » en pause (inclusion non activée)", GRAY))
    ignored = filters["ignorer"].get(account)
    if ignored:
        print(color(f"    filtres communs désactivés pour ce compte : {len(ignored)}", YELLOW))


def analyse_account(account, feeds, filters):
    """Analyse chaque flux du compte, puis une synthèse : filtres et doublons entre flux."""
    print("\n" + color(f"########## compte {account}", BOLD, CYAN))
    describe_filters(account, filters)
    first_seen = {}     # lien -> flux où il apparaît en premier
    duplicates = []     # (chemin, flux d'origine, flux en double)
    total = excluded = 0
    for feed in feeds:
        url = feed["url"]
        for e, rule in analyse_feed(url, fetch_feed(url), account, filters):
            total += 1
            if rule:
                excluded += 1
                continue
            link = clean_link((e.get("link") or "").strip())
            if link in first_seen:
                duplicates.append((unquote(urlparse(link).path), first_seen[link], url))
            else:
                first_seen[link] = url
    print("\n" + color(f"=== synthèse du compte {account}", BOLD, MAGENTA))
    print(f"    articles dans les flux : {total}")
    print(f"    exclus par les filtres : {color(str(excluded), RED if excluded else GREEN)}")
    print(f"    en double (même lien)  : {color(str(len(duplicates)), YELLOW if duplicates else GREEN)}")
    print("    " + color(f"retenus pour publication : {total - excluded - len(duplicates)}", BOLD, GREEN)
          + "  (seuls les articles pas encore vus partent au lancement suivant)")
    for path, src, dup in duplicates[:10]:
        print(f"      {color('doublon', YELLOW)} {path}")
        print(f"        dans {src} et {dup}")
    if len(duplicates) > 10:
        print(f"      … et {len(duplicates) - 10} autre(s)")


# --------------------------------------------------------------- programme
def main():
    if "--genkey" in sys.argv:
        raw = secrets.token_bytes(32)
        sk = int.from_bytes(raw, "big") % (N - 1) + 1
        print("Clé privée (secrète, à mettre dans le secret GitHub) :", bech32_encode("nsec", _b(sk)))
        print("Clé publique (à partager) :", bech32_encode("npub", pubkey(sk)))
        return

    settings = load_settings()
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    nostr = load_nostr()

    if "--preparer" in sys.argv:
        # Première étape du workflow : faut-il publier, et pour quels groupes ?
        # Lancement automatique (--planifie) : seulement si le créneau est atteint.
        # --tous (Analyser, Aperçu) : garde aussi les groupes sans compte Nostr (« aucun »).
        due = "--planifie" not in sys.argv or is_due(state, settings)
        print(f"Fréquence : toutes les {settings['frequence']} min. "
              + ("Publication." if due else "Pas encore l'heure : rien à faire."))
        comptes = []
        for group in load_feeds():
            account = nostr_for(group, nostr)
            if account or "--tous" in sys.argv:
                comptes.append({"compte": group, "secret": secret_name_for(account) if account else "AUCUN"})
        print("Groupes :", ", ".join(c["compte"] for c in comptes) or "aucun")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                out.write(f"a_faire={'oui' if due and comptes else 'non'}\n")
                out.write(f"comptes={json.dumps(comptes)}\n")
        return

    import feedparser  # installé par le workflow (après l'étape de préparation)
    preview = "--apercu" in sys.argv
    accounts = load_feeds()
    all_feeds = dict(accounts)  # tous les groupes de feeds.txt, même si ce lancement n'en traite qu'un
    all_groups = set(accounts)
    if "--compte" in sys.argv:
        # Le workflow traite un compte à la fois et ne lui donne que sa clé (NOSTR_NSEC).
        only = sys.argv[sys.argv.index("--compte") + 1]
        accounts = {only: accounts.get(only, [])}
    filters = load_filters()
    if "--analyse" in sys.argv:
        # Liste tous les articles de chaque flux, sans rien publier ni enregistrer.
        for account, feeds in accounts.items():
            analyse_account(account, feeds, filters)
        return

    relays = load_relays()
    print(f"Fréquence : toutes les {settings['frequence']} min")
    if not preview:
        state["_dernier_creneau"] = [settings["frequence"], current_slot(settings["frequence"])]
    relays_sig = " ".join(sorted(relays))
    declared = state.setdefault("_relais_declares", {})  # compte -> relais déjà déclarés
    published_links = state.setdefault("_liens", {})     # compte -> derniers liens publiés

    to_send = []      # (compte, clé d'état, entry_id, lien, event)
    relay_lists = []  # (compte, event)
    now = int(time.time())
    day = today_paris()
    journal = {}      # compte -> articles écartés pendant ce lancement (exclus.json)
    if not preview:
        rename_journal(apply_instructions(state, nostr, set(accounts), all_groups))
        prune_removed_feeds(state, all_feeds, nostr)  # après les renommages : leur mémoire est déjà déplacée
    for account, feeds in accounts.items():
        client = nostr["clients"].get(nostr_for(account, nostr) or "")  # None : pas de tag client
        if preview:
            sk = 1  # clé factice : l'aperçu ne publie rien
            act = run = today = None
        else:
            if nostr_for(account, nostr) is None:
                print(color(f"[{account}] aucun compte Nostr : groupe non publié", GRAY))
                continue
            act = activity_for(state, account, day)
            today = act["jours"][day]
            run = act["lancement"] = {"t": now, "cle_manquante": False, "flux_erreur": [], "nouveaux_flux": []}
            secret_name = secret_name_for(nostr_for(account, nostr))
            nsec = os.environ.get("NOSTR_NSEC") if "--compte" in sys.argv else os.environ.get(secret_name)
            if not nsec:
                print(color(f"[{account}] secret {secret_name} manquant : compte ignoré", YELLOW))
                run["cle_manquante"] = True
                continue
            sk = load_secret(nsec)
            npub = bech32_encode("npub", pubkey(sk))
            print(color(f"[{account}] {npub}", BOLD, CYAN))
            state.setdefault("_npub", {})[account] = npub  # affiché par la page d'administration
            if declared.get(account) != relays_sig:
                relay_lists.append((account, relay_list_event(sk, relays, int(time.time()))))
                print(f"  liste des relais du compte à (re)déclarer")

        for feed in feeds:
            url = feed["url"]
            key = f"{account}|{url}"
            parsed = fetch_feed(url)
            entries = parsed.entries
            if not entries:
                why = []
                if parsed.get("status"):
                    why.append(f"réponse HTTP {parsed.status}")
                if parsed.get("bozo_exception"):
                    why.append(f"erreur : {str(parsed.bozo_exception)[:150]}")
                print(color(f"  {url} : aucun article ({', '.join(why) or 'flux vide'})", RED))
                if run is not None:
                    run["flux_erreur"].append({"url": url, "raison": ", ".join(why) or "flux vide"})
                continue
            if preview:
                kept = [e for e in entries if not judge(e, account, filters)[0]]
                print("\n" + color(f"===== [{account}] {url}", BOLD, CYAN) + " "
                      + color(f"({len(entries) - len(kept)} article(s) sur {len(entries)} exclus par les filtres)", RED))
                for e in kept[:2]:
                    print("-" * 40 + "\n" + format_note(e, feed)[0])
                continue
            if key not in state:
                # Premier lancement : on mémorise sans publier, pour ne pas inonder.
                state[key] = [entry_id(e) for e in entries][:KEEP_SEEN]
                print(f"  {url} : nouveau flux, {len(entries)} articles mémorisés sans publier")
                run["nouveaux_flux"].append({"url": url, "articles": len(entries)})
                continue
            seen = set(state[key])
            new = [e for e in entries if entry_id(e) not in seen]
            # Filtres (filtres.txt) : les articles exclus sont mémorisés sans être publiés.
            excluded = Counter()
            for e in list(new):
                rule = judge(e, account, filters)[0]
                if rule:
                    excluded[rule] += 1
                    journal.setdefault(account, []).append(journal_entry(
                        e, url, "selection" if rule == "hors sélection" else "filtre", rule))
                    new.remove(e)
                    state[key] = ([entry_id(e)] + state[key])[:KEEP_SEEN]
            limit = feed["max"]  # max=N sur la ligne du flux (None = tous les articles)
            skipped = []
            if limit and len(new) > limit:
                # On garde les plus récents ; les autres sont mémorisés sans être publiés.
                new, skipped = new[:limit], new[limit:]
                state[key] = ([entry_id(e) for e in skipped] + state[key])[:KEEP_SEEN]
            # Un lien déjà publié sur ce compte (ou déjà prévu dans ce lancement) n'est pas republié :
            # certains médias diffusent le même article sous deux titres.
            known = set(published_links.get(account, [])) | {l for a, _, _, l, _ in to_send if a == account}
            duplicates = 0
            for e in reversed(new):  # du plus ancien au plus récent
                link = clean_link((e.get("link") or "").strip())
                if link and link in known:
                    duplicates += 1
                    journal.setdefault(account, []).append(journal_entry(e, url, "doublon"))
                    state[key] = ([entry_id(e)] + state[key])[:KEEP_SEEN]
                    continue
                known.add(link)
                content, tags = format_note(e, feed)
                if client:
                    tags.append(["client", client])  # mention « via … » choisie pour ce compte Nostr
                now += 1  # horodatages distincts : l'ordre est conservé
                to_send.append((account, key, entry_id(e), link, make_event(sk, content, tags, now)))
            today["exclus"] += sum(excluded.values())
            today["doublons"] += duplicates
            today["max"] += len(skipped)
            print(f"  {url} : " + color(f"{len(new) - duplicates} nouvel(s) article(s)", GREEN)
                  + (color(f", {len(skipped)} ignoré(s) (limite de {limit})", YELLOW) if skipped else "")
                  + (color(f", {duplicates} en double ignoré(s) (lien déjà publié)", YELLOW) if duplicates else "")
                  + "".join(color(f", {n} exclu(s) ({r})", RED) for r, n in excluded.items()))

    if preview:
        return
    if relay_lists:
        targets = relays + [r for r in INDEX_RELAYS if r not in relays]
        print("Déclaration des relais des comptes :")
        accepted = asyncio.run(publish([ev for _, ev in relay_lists], targets))
        for account, ev in relay_lists:
            if ev["id"] in accepted:
                declared[account] = relays_sig
    if to_send:
        print("Publication des articles :")
        by_relay = {}
        accepted = asyncio.run(publish([ev for *_, ev in to_send], relays, by_relay))
        for account, key, eid, link, ev in to_send:
            if ev["id"] in accepted:  # marqué vu seulement si au moins un relais l'a pris
                state[key] = ([eid] + state[key])[:KEEP_SEEN]
                if link:
                    published_links[account] = ([link] + published_links.get(account, []))[:KEEP_SEEN]
                act = activity_for(state, account, day)
                act["jours"][day]["notes"] += 1
                act["derniere"] = int(time.time())
        # Relais qui n'ont pas pris toutes les notes d'un compte (affiché par la page d'administration)
        for account in {a for a, *_ in to_send}:
            ids = {ev["id"] for a, *_, ev in to_send if a == account}
            activity_for(state, account, day)["relais"] = {
                "t": now, "total": len(relays),
                "echec": [r for r in relays if not ids <= by_relay.get(r, set())]}
        print(color(f"Publié : {len(accepted)}/{len(to_send)}", BOLD, GREEN if accepted else RED))

    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    save_journal(journal)


if __name__ == "__main__":
    main()
