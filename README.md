# actus-rss

Bot Nostr d'actualités : publie automatiquement les nouveaux articles de flux RSS
sur un ou plusieurs comptes Nostr, à la fréquence de ton choix (20 minutes par défaut), avec GitHub Actions.

Les flux sont rangés en **groupes de flux** (chacun avec ses filtres et sa mémoire), et chaque groupe
publie sur un **compte Nostr** choisi. Plusieurs groupes peuvent publier sur le même compte.

## Fichiers

| Fichier | Rôle |
|---|---|
| `feeds.txt` | les flux et le groupe de chacun |
| `nostr.txt` | les comptes Nostr, et le compte Nostr de chaque groupe (facultatif) |
| `relays.txt` | les relais de publication, communs à tous les groupes |
| `settings.txt` | la fréquence de publication |
| `filtres.txt` | les articles à ne pas publier, ou à publier seulement (groupe par groupe) |
| `index.html` | la page d'administration (groupes, filtres, comptes Nostr, réglages, suivi) |
| `actus-rss.py` | le programme d'actus-rss |
| `requirements.txt` | les bibliothèques à installer |
| `.github/workflows/actus-rss.yml` | le lancement automatique (toutes les 10 minutes, publication selon `settings.txt`) |
| `state.json` | la mémoire d'actus-rss (articles déjà vus), rangée dans la branche `etat` : ne pas modifier ni supprimer |
| `exclus.json` | le journal des articles écartés (filtres, hors sélection, doublons) des 7 derniers jours, dans la branche `etat` |

## Format de feeds.txt

Une ligne par flux : adresse du flux, groupe, emoji, hashtags, `max=N`, `categories=non`.
Seuls l'adresse et le groupe sont obligatoires.

```
https://fr.euronews.com/rss monde 🇪🇺 #Euronews #actualites
https://www.france24.com/fr/rss monde 📺 #France24 #actualites max=3
```

`max=N` : au plus N articles de ce flux à chaque publication ; seuls les plus récents
sont publiés, les autres sont ignorés. Sans `max=N`, tous les nouveaux articles sont publiés.

`categories=non` : pas de hashtags tirés des catégories de l'article. Par défaut, jusqu'à 3
sont ajoutés quand le média en fournit (rubrique, ville…).

Note publiée :

```
🇪🇺 Titre de l'article

https://lien-de-l-article

#Euronews #actualites #Catégorie
```

## Format de settings.txt

```
frequence: 20
jeton_expire: 2027-03-20
```

- `frequence` : minutes entre deux publications, multiple de 10 (10, 20, 30, 60…).
- `jeton_expire` (facultatif) : date d'expiration du jeton de la page d'administration.
  La page affiche les jours restants et prévient 14 jours avant. actus-rss ignore cette ligne.

## Format de nostr.txt

Géré par la page d'administration (onglet Comptes Nostr, et compte Nostr dans le formulaire de chaque groupe).

```
compte france24                 un compte Nostr : sa clé est dans le secret NOSTR_NSEC_FRANCE24
groupe france24 -> france24     le groupe france24 publie sur ce compte
groupe france24-afp -> france24 un second groupe sur le même compte
groupe essai -> aucun           ce groupe ne publie pas (Analyser et Aperçu restent possibles)
client france24 -> France 24 Bot   facultatif : tag ["client", "France 24 Bot"] joint aux notes de ce compte
renommage sport -> rugby        consigne : actus-rss déplace la mémoire du groupe renommé
reprise essai 2026-12-27T15:00  consigne : retour de « aucun », articles présents mémorisés sans publication
```

- Sans `nostr.txt`, ou pour un groupe qui n'y figure pas, le groupe publie sur le compte Nostr de même nom.
- Les consignes sont écrites par la page, appliquées une seule fois par actus-rss, puis retirées par la page.
- Renommer un groupe conserve sa mémoire, ses filtres, son activité et son journal : aucun article republié.
- Renommer un compte Nostr change le nom de son secret : crée le nouveau secret avec la même clé nsec.
- La ligne `client` (50 caractères au plus) ajoute aux notes du compte le tag `client` de la NIP-89 : certains clients Nostr
  affichent alors « via France 24 Bot » sous la note. Sans cette ligne, aucun tag `client` n'est ajouté.
  Une version d'actus-rss antérieure à cette option refuse la ligne `client` : mets à jour `actus-rss.py` avant d'en saisir une.
- La page enregistre tous les fichiers modifiés en un seul commit.

## Format de filtres.txt

Une règle par ligne. Le texte est cherché dans l'URL (`url`), le titre (`titre`) ou les
catégories (`categorie`) de l'article. Majuscules et accents ne comptent pas.

**Exclusions** : un article qui correspond est mémorisé sans être publié.

```
url: /vidéo/                    pour tous les groupes : l'URL contient « /vidéo/ »
titre: 🔴                       pour tous les groupes : le titre contient « 🔴 »
lexpress url: /styles/          seulement pour le groupe lexpress
```

**Inclusions** (facultatives, groupe par groupe) : le groupe ne publie que les articles qui
correspondent à au moins une de ses règles `seulement`, puis applique les exclusions.

```
rugby inclusion: oui            active les règles « seulement » du groupe rugby
rugby seulement titre: rugby
rugby seulement categorie: Rugby
rugby ignorer url: /sport/      la règle commune « url: /sport/ » ne s'applique pas à rugby
```

- Sans la ligne `inclusion: oui`, les règles `seulement` du groupe sont en pause.
- Avec `inclusion: oui` mais aucune règle `seulement`, le groupe publie normalement.
- `seulement`, `ignorer` et `inclusion` ne peuvent pas servir de nom de groupe.

Sans fichier `filtres.txt`, tous les articles sont publiés. Pour vérifier des règles sans rien
publier : bouton **Analyser** de la page (ou Run workflow → « Analyse des flux ») ; les articles
sont marqués SÉLECTIONNÉ ou EXCLU, avec la règle en cause.

## Mise en route

1. **Dépôt** : crée un dépôt **public** nommé `actus-rss` (Actions et Pages gratuits et illimités).
2. **Fichiers** : envoie `actus-rss.py`, `feeds.txt`, `relays.txt`, `settings.txt`, `filtres.txt`, `requirements.txt`, `index.html`
   et `README.md` à la racine (Add file → Upload files). Crée le workflow avec
   Add file → Create new file, nom exact `.github/workflows/actus-rss.yml`, et colle son contenu.
3. **Droits du workflow** : Settings → Actions → General → Workflow permissions →
   « Read and write permissions ».
4. **Page d'administration** : Settings → Pages → Deploy from a branch → `main` / `(root)`.
   Adresse : `https://ton-compte.github.io/actus-rss/`.
5. **Jeton pour la page** : Settings (profil) → Developer settings → Personal access tokens →
   Fine-grained tokens. Uniquement le dépôt `actus-rss`. Permissions : Contents = Read and write,
   Secrets = Read-only (facultatif, pour voir les clés manquantes),
   Actions = Read and write (facultatif, pour les boutons Analyser, Aperçu et Publier de la page).

## Tester sans clé

Bouton **Aperçu** de la page d'administration, ou Actions → « actus-rss » → Run workflow →
coche « Aperçu seulement ».
Le journal de chaque groupe (étape « Publier ») affiche les 2 dernières notes de chaque flux,
sans rien publier.

## Activer un compte Nostr

Settings → Secrets and variables → Actions → New repository secret :
nom `NOSTR_NSEC_` + nom du compte Nostr en majuscules (`monde` → `NOSTR_NSEC_MONDE`),
valeur = la clé `nsec1…` du compte. Utilise une clé dédiée à actus-rss, jamais ta clé personnelle.
L'onglet Nostr de la page indique le secret à créer et affiche une clé verte quand il existe.

## Bon à savoir

- Un groupe dont le compte Nostr n'a pas de clé est ignoré, sans erreur.
- Nouveau flux ou flux déplacé dans un autre groupe : le premier lancement mémorise les articles
  déjà parus sans les publier. Pas de rafale, pas de doublon. Un groupe renommé garde sa mémoire.
- La mémoire d'un flux retiré de son groupe est effacée au lancement suivant : s'il revient plus tard
  (dans ce groupe ou un autre), il repart comme un nouveau flux au lieu de republier tout ce qui est paru entre-temps.
- Le workflow se lance toutes les 10 minutes et publie seulement quand la fréquence choisie est atteinte ;
  les autres lancements s'arrêtent en quelques secondes. « Run workflow » publie tout de suite.
- Chaque groupe est traité à son tour, dans sa propre étape, qui ne reçoit que la clé de son compte
  Nostr (`NOSTR_NSEC_…`). L'onglet Actions affiche une étape par groupe.
- Si aucun relais n'accepte une note, elle est retentée au lancement suivant.
- Chaque groupe déclare automatiquement les relais de `relays.txt` dans le profil de son compte Nostr,
  et les redéclare quand tu modifies la liste.
- Le journal de chaque lancement (onglet Actions) affiche le `npub` du compte Nostr de chaque groupe
  et les relais qui ont accepté les notes.
- La page d'administration affiche la `npub` de chaque compte Nostr (onglet Nostr) et l'activité de chaque groupe (onglet Suivi) :
  notes publiées par jour (7 derniers jours), par semaine (8 semaines) et par mois (12 mois), articles exclus,
  doublons, flux ou relais en erreur. La même activité est additionnée pour chaque compte Nostr.
  actus-rss note ces informations dans `state.json` à chaque publication et garde les compteurs de chaque jour pendant 400 jours.
- Le détail de chaque groupe (onglet Suivi) liste aussi les articles écartés des 7 derniers jours,
  avec la règle en cause : toucher un titre ouvre l'article, « Voir la règle » mène au filtre.
  Ce journal (`exclus.json`) est limité à 300 entrées par groupe ; une erreur d'écriture n'empêche
  jamais la publication.
- actus-rss se présente aux sites des flux sous le nom « actus-rss ».
- Les paramètres de suivi publicitaire (`utm_…`, `at_…`, `xtor`…) sont retirés des liens publiés.
- Un lien déjà publié par un groupe n'est pas republié par ce groupe, même sous un autre titre ou depuis un autre flux.
- Si un site refuse la lecture d'un flux, actus-rss réessaie aussitôt en se présentant autrement ; en cas d'échec,
  les articles seront publiés au lancement suivant.
- Le réglage avancé (nombre maximum de hashtags tirés des catégories) est en haut de `actus-rss.py`.
