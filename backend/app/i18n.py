"""Server-side half of the English/French interface.

The app sends X-App-Lang on every request (or ?lang= on a plain
navigation). The middleware in main.py stores it in current_lang for the
request, and translates the human-readable fields of JSON responses
("detail", "message", "messages", "error", "last_problem") on the way out.

The messages themselves stay English in the code, in logs and in the
database. Translation is a table of English patterns and their French
equivalents, applied in order, so a message assembled from several parts
(an SMTP failure plus its diagnosis, say) is translated part by part.
Anything the table doesn't know -- an error text from a mail server or
from Python -- passes through unchanged.

Notification emails have no request behind them, so they use the language
saved with the email settings (the language of whoever last saved them).
"""
import functools
import re
from contextvars import ContextVar

SUPPORTED = ("en", "fr")
current_lang: ContextVar[str] = ContextVar("current_lang", default="en")


def normalize(value) -> str:
    v = str(value or "").strip().lower()[:2]
    return v if v in SUPPORTED else "en"


# Exact phrases: export template labels, email subjects and bodies.
_FR_PHRASES = {
    "Servings": "Portions",
    "Prep": "Préparation",
    "Cook": "Cuisson",
    "Total": "Total",
    "Real-world cook time": "Temps de cuisson réel",
    "Ingredients": "Ingrédients",
    "Instructions": "Préparation",
    "Notes": "Notes",
    "Source": "Source",
    "handwritten / manual entry": "saisie manuelle ou manuscrite",
    # How the recipe came in, as the recipe page's badge says it (frontend
    # sourceBadge); the export showed the stored code ("import", "url").
    "Web": "Web", "PDF": "PDF", "Document": "Document", "Screenshot": "Capture d'écran", "Email": "Courriel", "Imported": "Importée",
    "Feed": "Fil",
    "Ingested:": "Reçues :",
    "Failed:": "En échec :",
    "Not followed:": "Non suivis :",
    "(unknown subject)": "(objet inconnu)",
}


def t(text: str, lang: str | None = None) -> str:
    """An exact phrase in the request's (or the given) language."""
    if (lang or current_lang.get()) != "fr":
        return text
    return _FR_PHRASES.get(text, text)


def _p(english: str, french: str):
    return re.compile(english, re.DOTALL), french


# Ordered: longer and more specific patterns before the fragments they
# contain. French uses a (regular) space before ":"; Quebec style.
_FR_PATTERNS = [
    # The Feeds page (0256). The feed's own name and the reasons a fetch
    # failed (translated below) pass through.
    _p(r"This feed can't be read\.", "Ce fil ne peut pas être lu."),
    _p(r"This feed is too large to read\.", "Ce fil est trop gros pour être lu."),
    _p(r"^(.+) asks for a browser check \(Cloudflare\), which a feed reader can't pass\.$",
       r"\1 demande une vérification de navigateur (Cloudflare), qu'un lecteur de fils ne peut pas passer."),
    _p(r"^(.+) refused the feed \(HTTP (\d+)\): the site turns away feed readers it doesn't know\.$",
       r"\1 a refusé le fil (HTTP \2) : le site renvoie les lecteurs de fils qu'il ne connaît pas."),
    _p(r"^(.+) refused the post \(HTTP (\d+)\): the site turns away feed readers it doesn't know\.$",
       r"\1 a refusé l'article (HTTP \2) : le site renvoie les lecteurs de fils qu'il ne connaît pas."),
    _p(r"^(.+) is busy or limiting requests \(HTTP (\d+)\)\. Try again later\.$",
       r"\1 est occupé ou limite les requêtes (HTTP \2). Réessayez plus tard."),
    _p(r"No RSS or Atom feed found at this address\.", "Aucun fil RSS ou Atom trouvé à cette adresse."),
    _p(r"Already in your feeds\.", "Déjà dans vos fils."),
    _p(r"At most (\d+) rules in a list\.", r"Au plus \1 règles par liste."),
    _p(r"At most (\d+) staples\.", r"Au plus \1 produits de base."),
    _p(r"A staple is at most (\d+) characters\.", r"Un produit de base a au plus \1 caractères."),
    _p(r"At most (\d+) ingredients of (\d+) characters can be chosen\.", r"Au plus \1 ingrédients de \2 caractères peuvent être choisis."),
    _p(r"This file can't be read as OPML\.", "Ce fichier ne peut pas être lu comme OPML."),
    _p(r"This file is over 1 MB, too large for a list of feeds\.", "Ce fichier dépasse 1 Mo, trop pour une liste de fils."),
    _p(r"No feeds found in this file\.", "Aucun fil trouvé dans ce fichier."),
    _p(r"Not an http or https address\.", "Pas une adresse http ou https."),
    _p(r"In the file twice\.", "Deux fois dans le fichier."),
    _p(r"Its address couldn't be checked in time; add it by hand\.", "Son adresse n'a pas pu être vérifiée à temps; ajoutez-le à la main."),
    _p(r"A rule is at most (\d+) characters\.", r"Une règle a au plus \1 caractères."),
    _p(r"You have (\d+) feeds, the most there can be\. Remove one to add another\.",
       r"Vous avez \1 fils, le maximum. Retirez-en un pour en ajouter un autre."),
    _p(r"Only http and https addresses can be added\.", "Seules les adresses http et https peuvent être ajoutées."),
    _p(r"This feed is no longer in your list\.", "Ce fil n'est plus dans votre liste."),
    _p(r"This item is no longer in your feeds\.", "Cet élément n'est plus dans vos fils."),
    _p(r"A feed needs a name\.", "Un fil doit avoir un nom."),
    _p(r"Your feeds are already being refreshed\.", "Vos fils sont déjà en cours d'actualisation."),
    _p(r"An added item stays in the Feed tab\.", "Un élément ajouté reste dans l'onglet Fil."),
    _p(r"Only a dismissed item can be restored\.", "Seul un élément écarté peut être remis."),
    _p(r"This item has no link to open\.", "Cet élément n'a pas de lien à ouvrir."),
    _p(r"This recipe couldn't be read\. Open the original to see it\.",
       "Cette recette n'a pas pu être lue. Ouvrez l'original pour la voir."),
    _p(r"This recipe couldn't be saved\. Try again\.", "Cette recette n'a pas pu être enregistrée. Réessayez."),
    _p(r"^Already added\.$", "Déjà ajoutée."),
    _p(r"^Already in your library, in Recently deleted\.$", "Déjà dans votre bibliothèque, dans Récemment supprimées."),
    _p(r"^Already in your library\.$", "Déjà dans votre bibliothèque."),
    # source_detail, as email's "via the link ... in the body" lines are.
    _p(r"^Added to your recipes, from the feed (.+)\. A recipe with this title was already in your library\.$",
       r"Ajoutée à vos recettes, du fil \1. Une recette de ce titre était déjà dans votre bibliothèque."),
    _p(r"^Added to your recipes, from the feed (.+)\.$", r"Ajoutée à vos recettes, du fil \1."),
    _p(r"^from the feed (.+)$", r"du fil \1"),
    _p(r"At most (\d+) tags can be selected at once\.", r"Au plus \1 étiquettes peuvent être choisies à la fois."),
    _p(r"This archive's list of files is too large\.", "La liste des fichiers de cette archive est trop grande."),
    # Request guards
    _p(r"This host name isn't allowed\. Add it to RECIPE_APP_ALLOWED_HOSTS in docker-compose\.yml\.",
       "Ce nom d'hôte n'est pas autorisé. Ajoutez-le à RECIPE_APP_ALLOWED_HOSTS dans docker-compose.yml."),
    _p(r"Missing X-Requested-With header\. This request must come from the What to eat\? page\.",
       "En-tête X-Requested-With manquant. Cette requête doit venir de la page On mange quoi?."),
    _p(r"Missing X-Requested-With header\. Requests that change data must send it\.",
       "En-tête X-Requested-With manquant. Les requêtes qui modifient des données doivent l'envoyer."),
    _p(r"Missing or invalid X-API-Key header\.", "En-tête X-API-Key manquant ou invalide."),
    _p(r"Too many requests, slow down\.", "Trop de requêtes; ralentissez."),

    # Settings password (admin_lock.py)
    _p(r"^Locked\. Enter the settings password\.$", "Verrouillé. Entrez le mot de passe des paramètres."),
    _p(r"^Create a settings password first\.$", "Créez d'abord un mot de passe pour les paramètres."),
    _p(r"^A settings password already exists\.$", "Un mot de passe des paramètres existe déjà."),
    _p(r"^The password must be at least (\d+) characters\.$", r"Le mot de passe doit compter au moins \1 caractères."),
    _p(r"^The password can be at most (\d+) characters\.$", r"Le mot de passe peut compter au plus \1 caractères."),
    _p(r"^Too many wrong passwords\. Try again in (\d+) seconds\.$",
       r"Trop de mots de passe erronés. Réessayez dans \1 secondes."),
    _p(r"^Wrong password\.$", "Mot de passe erroné."),
    # Settings -> HTTPS: the cPanel login saved in the app
    _p(r"^CPANEL_TOKEN is set in \.env, so CPANEL_BASE_URL must be too: the token isn't sent to a cPanel "
       r"address entered in Settings\.$",
       "CPANEL_TOKEN est dans .env, donc CPANEL_BASE_URL doit y être aussi : le jeton n'est pas envoyé à "
       "une adresse cPanel saisie dans Paramètres."),
    _p(r"^The saved cPanel token can't be read \(the encryption key changed or is missing\)\. "
       r"Enter it again in Settings → HTTPS\.$",
       "Le jeton cPanel enregistré ne peut pas être lu (la clé de chiffrement a changé ou manque). "
       "Entrez-le de nouveau dans Paramètres → HTTPS."),
    _p(r"^Enter the cPanel username\.$", "Entrez le nom d'utilisateur cPanel."),
    _p(r"^Enter the cPanel address as https://host:port, e\.g\. https://cpanel\.example\.com:2083\.$",
       "Entrez l'adresse cPanel sous la forme https://hôte:port, p. ex. https://cpanel.example.com:2083."),
    _p(r"^Enter the name to use, e\.g\. pantry\.example\.com\.$",
       "Entrez le nom à utiliser, p. ex. pantry.example.com."),
    _p(r"^The token wasn't saved: encryption\.key in the data folder is damaged \(the email password uses it "
       r"too\)\. Put back the copy it came from; or delete it and save the token again, which makes a new key, "
       r"then enter the email password again in Settings → Email ingest\.$",
       "Le jeton n'a pas été enregistré : encryption.key, dans le dossier de données, est endommagé (le mot de "
       "passe du courriel l'utilise aussi). Remettez la copie d'origine; ou supprimez-le et enregistrez de "
       "nouveau le jeton, ce qui crée une nouvelle clé, puis entrez de nouveau le mot de passe du courriel dans "
       "Paramètres → Réception par courriel."),
    _p(r"^Enter the name to use \(e\.g\. pantry\.example\.com\) with the cPanel login above, then save\.$",
       "Entrez le nom à utiliser (p. ex. pantry.example.com) avec l'identifiant cPanel ci-dessus, puis "
       "enregistrez."),
    _p(r"^This page can only set up (\S+), the saved name\. To use another name, change it with the cPanel "
       r"login above\.$",
       r"Cette page ne peut configurer que \1, le nom enregistré. Pour utiliser un autre nom, changez-le avec "
       r"l'identifiant cPanel ci-dessus."),
    _p(r"^Settings → HTTPS still needs: (.*)\. Fill them in with the cPanel login and save\.$",
       r"Paramètres → HTTPS demande encore : \1. Remplissez-les avec l'identifiant cPanel et enregistrez."),
    _p(r"cPanel username(?=[,.])", "nom d'utilisateur cPanel"),
    _p(r"API token(?=[,.])", "jeton d'API"),
    _p(r"cPanel address(?=[,.])", "adresse cPanel"),
    # Only in the "still needs" list above (already French by now: it
    # starts "Paramètres → HTTPS demande encore"), not any "name" after a comma.
    _p(r"^(Paramètres → HTTPS demande encore : (?:[^.]*?, )?)name(?=[,.])", r"\1nom"),
    _p(r"^cPanel refused the login\. Check the cPanel username and API token in Settings → HTTPS\.$",
       "cPanel a refusé la connexion. Vérifiez le nom d'utilisateur cPanel et le jeton d'API dans Paramètres → "
       "HTTPS."),
    _p(r"^cPanel's answer wasn't JSON\. Check the cPanel address \(e\.g\. https://host:2083\)\.$",
       "La réponse de cPanel n'était pas du JSON. Vérifiez l'adresse cPanel (p. ex. https://hôte:2083)."),
    _p(r"^HTTPS is on, so this opens only at the secure address: ",
       "HTTPS est activé, donc ceci s'ouvre seulement à l'adresse sécurisée : "),
    _p(r"^The new password couldn't be saved\. The email password and HTTPS were already cleared; try again\. ",
       "Le nouveau mot de passe n'a pas pu être enregistré. Le mot de passe de courriel et HTTPS ont déjà été "
       "effacés; réessayez. "),
    _p(r"^The saved cPanel token in the data folder's https/ folder can't be removed \((.*?)\), so the new password "
       r"wasn't created: it would still open that token\. Fix that folder's permissions on the server \(the app must "
       r"be able to write to it\), then try again\. The email password and HTTPS were already cleared\.$",
       r"Le jeton cPanel enregistré dans le dossier https/ du dossier de données ne peut pas être retiré (\1); le "
       r"nouveau mot de passe n'a donc pas été créé, car il ouvrirait encore ce jeton. Corrigez les permissions de ce "
       r"dossier sur le serveur (l'application doit pouvoir y écrire), puis réessayez. Le mot de passe de courriel et "
       r"HTTPS ont déjà été effacés."),
    _p(r"^A restore is running; the backup will be made at the next check\.$",
       "Une restauration est en cours; la sauvegarde sera faite à la prochaine vérification."),
    _p(r"^A backup is already being made\.$", "Une sauvegarde est déjà en cours."),
    _p(r"^The backup folder (.*?) can't be created \((.*)\)\.$", r"Le dossier de sauvegarde \1 ne peut pas être créé (\2)."),
    _p(r"^The backup folder (.*?) can't be read \((.*)\)\.$", r"Le dossier de sauvegarde \1 ne peut pas être lu (\2)."),
    _p(r"^Not enough free space in (.*?): (\d+) MB free, (\d+) MB needed\.$",
       r"Pas assez d'espace libre dans \1 : \2 Mo libres, \3 Mo nécessaires."),
    _p(r"^The backup couldn't be written to (.*?) \((.*)\)\.$", r"La sauvegarde n'a pas pu être écrite dans \1 (\2)."),
    _p(r"^The backup failed \((\w+)\); Settings -> Logs has the details\.$",
       r"La sauvegarde a échoué (\1); Paramètres → Journal donne les détails."),
    _p(r"^The new password couldn't be saved; try again\. ",
       "Le nouveau mot de passe n'a pas pu être enregistré; réessayez. "),
    _p(r"^HTTPS setup is running\. Try again when it has finished\.$",
       "La configuration HTTPS est en cours. Réessayez quand elle sera terminée."),

    # Uploads and ingest
    _p(r"File too large \(max (\d+) MB\)\.", r"Fichier trop volumineux (maximum \1 Mo)."),
    _p(r"Uploaded file is empty\.", "Le fichier envoyé est vide."),
    _p(r"File does not look like a valid image\.", "Le fichier ne semble pas être une image valide."),
    _p(r"File could not be decoded as a valid image\.", "Le fichier n'a pas pu être lu comme une image valide."),
    _p(r"Unknown expected file type\.", "Type de fichier attendu inconnu."),
    _p(r"Invalid image reference\.", "Référence d'image invalide."),
    _p(r"That photo isn't a pending upload; upload it again\.",
       "Cette photo n'est pas un envoi en attente; envoyez-la de nouveau."),
    _p(r"Unknown image reference -- upload the image first\.",
       "Référence d'image inconnue : envoyez d'abord l'image."),
    _p(r"Too many links in one batch \(max (\d+)\)\. Split the list and send the rest separately\.",
       r"Trop de liens dans un même lot (maximum \1). Divisez la liste et envoyez le reste séparément."),
    _p(r"Too many files in one batch \(max (\d+)\)\. Send the rest separately\.",
       r"Trop de fichiers dans un même lot (maximum \1). Envoyez le reste séparément."),
    _p(r"These files total (\d+) MB; one batch can be at most (\d+) MB\. Send them in smaller groups\.",
       r"Ces fichiers totalisent \1 Mo; un lot peut faire au plus \2 Mo. Envoyez-les en plus petits groupes."),
    _p(r"PDF has (\d+) pages \(limit (\d+)\) -- too large to process\. Try splitting it first\.",
       r"Le PDF compte \1 pages (limite de \2) : trop volumineux à traiter. Essayez d'abord de le diviser."),
    _p(r"Reading this PDF's scanned pages took more than (\d+) minutes \(stopped at page (\d+)\)\. Try splitting it\.",
       r"La lecture des pages numérisées de ce PDF a pris plus de \1 minutes (arrêt à la page \2). Essayez de le diviser."),
    _p(r"Reading this PDF's scanned pages took more than (\d+) minutes \(stopped before page (\d+)\)\. Try splitting it\.",
       r"La lecture des pages numérisées de ce PDF a pris plus de \1 minutes (arrêt avant la page \2). Essayez de le diviser."),
    _p(r"Page (\d+) of this PDF holds more text than a recipe page \(over (\d+),(\d{3}) characters\)\. Try a PDF of just the recipe\.",
       r"La page \1 de ce PDF contient plus de texte qu'une page de recette (plus de \2 \3 caractères). Essayez un PDF de la recette seulement."),
    _p(r"This PDF holds more text than a recipe \(over (\d+),(\d{3}) characters by page (\d+)\)\. Try a PDF of just the recipe\.",
       r"Ce PDF contient plus de texte qu'une recette (plus de \1 \2 caractères à la page \3). Essayez un PDF de la recette seulement."),
    _p(r"Page (\d+) of this PDF is damaged and can't be checked before it's read\. Try printing it to a new PDF\.",
       r"La page \1 de ce PDF est endommagée et ne peut pas être vérifiée avant d'être lue. Essayez de l'imprimer dans un nouveau PDF."),
    _p(r"Page (\d+) of this PDF uses a kind of compression that can't be checked before it's read\. Try printing it to a new PDF\.",
       r"La page \1 de ce PDF utilise une compression qui ne peut pas être vérifiée avant d'être lue. Essayez de l'imprimer dans un nouveau PDF."),
    _p(r"This PDF is damaged and can't be checked before it's read\. Try printing it to a new PDF\.",
       "Ce PDF est endommagé et ne peut pas être vérifié avant d'être lu. Essayez de l'imprimer dans un nouveau PDF."),
    _p(r"Page (\d+) of this PDF holds far more than a recipe \((\d+) MB of page content and fonts\)\. Try a PDF of just the recipe, or a screenshot\.",
       r"La page \1 de ce PDF contient bien plus qu'une recette (\2 Mo de contenu et de polices). Essayez un PDF de la recette seulement, ou une capture d'écran."),
    _p(r"Page (\d+) of this PDF holds far more than a recipe \((\d+) MB of font character maps\)\. Try a PDF of just the recipe, or a screenshot\.",
       r"La page \1 de ce PDF contient bien plus qu'une recette (\2 Mo de tables de caractères des polices). Essayez un PDF de la recette seulement, ou une capture d'écran."),
    _p(r"Reading these images took more than (\d+) minutes\. Try fewer at a time\.",
       r"La lecture de ces images a pris plus de \1 minutes. Essayez-en moins à la fois."),
    _p(r"Not tried: the batch reached its (\d+)-minute limit\. Send it again\.",
       r"Pas essayé : le lot a atteint sa limite de \1 minutes. Envoyez-le de nouveau."),
    _p(r"Another batch import is still running\. Try again once it has finished\.",
       "Un autre ajout en lot est en cours. Réessayez quand il sera terminé."),
    _p(r"Could not read this PDF\.", "Impossible de lire ce PDF."),
    _p(r"Could not read this document\.", "Impossible de lire ce document."),
    _p(r"This file isn't a PDF, Word, text or Markdown file\.", "Ce fichier n'est pas un fichier PDF, Word, texte ou Markdown."),
    _p(r"This file isn't text that can be read\.", "Ce fichier n'est pas un texte lisible."),
    _p(r"This Word file has too many parts to read\.", "Ce fichier Word a trop de parties pour être lu."),
    _p(r"This Word file's text is too large to read\.", "Le texte de ce fichier Word est trop volumineux pour être lu."),
    _p(r"This Word file can't be read\.", "Ce fichier Word ne peut pas être lu."),
    _p(r"This text file is too large to be a recipe \(over 1 MB\)\.",
       "Ce fichier texte est trop volumineux pour être une recette (plus de 1 Mo)."),
    _p(r"This is a web page or an SVG image, not text: save the page as a PDF instead\.",
       "C'est une page Web ou une image SVG, pas du texte : enregistrez plutôt la page en PDF."),
    _p(r"Could not read text from this image\.", "Impossible de lire le texte de cette image."),
    _p(r"Could not read text from one of these images\.", "Impossible de lire le texte d'une de ces images."),
    _p(r"No images provided\.", "Aucune image fournie."),
    _p(r"Too many images \(max (\d+)\)\.", r"Trop d'images (maximum \1)."),
    _p(r"Only http/https URLs are supported\.", "Seules les URL http et https sont prises en charge."),
    _p(r"URL has no hostname\.", "L'URL n'a pas de nom d'hôte."),
    _p(r"The address contains a backslash or a control character\.",
       "L'adresse contient une barre oblique inverse ou un caractère de contrôle."),
    _p(r"The address's host is ambiguous\.", "Le nom d'hôte de l'adresse est ambigu."),
    _p(r"Could not resolve host\.", "Impossible de trouver ce nom d'hôte."),
    _p(r"URLs resolving to private/internal network addresses aren't allowed\.",
       "Les URL qui mènent à des adresses de réseau privé ou interne ne sont pas autorisées."),
    _p(r"(\S+) took longer than ([\d.]+) seconds to download\.",
       r"Le téléchargement de \1 a pris plus de \2 secondes."),
    _p(r"(\S+) is (\d+) MB; the limit is (\d+) MB\.", r"\1 fait \2 Mo; la limite est de \3 Mo."),
    _p(r"(\S+) is larger than (\d+) MB\.", r"\1 dépasse \2 Mo."),
    _p(r"Too many redirects, or a redirect with no Location header\.",
       "Trop de redirections, ou une redirection sans en-tête Location."),
    _p(r"Could not extract a recipe from this URL automatically\. Use manual entry instead, pasting from the page\.",
       "Impossible d'extraire automatiquement une recette de cette URL. Utilisez plutôt la saisie manuelle "
       "en collant le texte de la page."),

    # Validation (422) messages from our own validators, and the common
    # built-in ones
    _p(r"^Use dd:hh:mm or hh:mm, e\.g\. 00:01:30\.$",
       "Utilisez jj:hh:mm ou hh:mm, p. ex. 00:01:30."),
    _p(r"^Hours must be under 24 and minutes under 60, up to 60 days in total\.$",
       "Les heures doivent être inférieures à 24 et les minutes à 60, jusqu'à 60 jours au total."),
    _p(r"^invalid image reference$", "référence d'image invalide"),
    _p(r"^Field required$", "Champ obligatoire"),
    _p(r"^Input should be a valid (string|integer|boolean)$", "Valeur invalide"),
    _p(r"^String should have at most (\d+) characters$", r"Au plus \1 caractères"),
    _p(r"^List should have at most (\d+) items after validation, not (\d+)$", r"Au plus \1 éléments, pas \2"),

    # Recipes, tags, groups, export
    _p(r"Recipe not found", "Recette introuvable"),
    _p(r"Feed post not found", "Article introuvable"),
    _p(r"^A chosen tag isn't in the category it was sent as\.$",
       "Une étiquette choisie n'est pas dans la catégorie indiquée."),
    _p(r'There is already a group called "(.+?)"\.', r"Il existe déjà un groupe nommé « \1 »."),
    _p(r"Group not found", "Groupe introuvable"),
    _p(r"Built-in groups can't be deleted\.", "Les groupes intégrés ne peuvent pas être supprimés."),
    _p(r"No such group\.", "Ce groupe n'existe pas."),
    _p(r"Tag not found", "Étiquette introuvable"),
    _p(r"Only tags added in Settings can be deleted here\.",
       "Seules les étiquettes ajoutées dans les Paramètres peuvent être supprimées ici."),
    _p(r"Could not build the backup archive\.", "Impossible de créer l'archive de sauvegarde."),
    _p(r"There are no recipes to export\.", "Il n'y a aucune recette à exporter."),
    _p(r"Could not build the JSON archive\.", "Impossible de créer l'archive JSON."),
    _p(r"A backup is being restored\. Try again in a minute\.", "Une sauvegarde est en cours de restauration. Réessayez dans une minute."),
    _p(r"This isn't a full backup from Open the Pantry \(no recipes\.db inside\)\.",
       "Ce n'est pas une sauvegarde complète d'Open the Pantry (aucun recipes.db à l'intérieur)."),
    _p(r"The database in this backup is larger than 4 GB\.", "La base de données de cette sauvegarde dépasse 4 Go."),
    _p(r"The database in this backup is damaged \(integrity check failed\)\.",
       "La base de données de cette sauvegarde est endommagée (la vérification d'intégrité a échoué)."),
    _p(r"The database in this backup isn't Open the Pantry's\.", "La base de données de cette sauvegarde n'est pas celle d'Open the Pantry."),
    _p(r"The database in this backup can't be opened\.", "La base de données de cette sauvegarde ne peut pas être ouverte."),
    _p(r"This archive unpacks to more than 16 GB\.", "Cette archive dépasse 16 Go une fois décompressée."),
    _p(r"^Unknown restore\.$", "Restauration inconnue."),
    _p(r"That backup isn't waiting any more\. Choose the file again\.", "Cette sauvegarde n'est plus en attente. Choisissez de nouveau le fichier."),
    _p(r"A restore is already running\.", "Une restauration est déjà en cours."),
    _p(r"The app is busy \(an import or a scan is running\)\. Try again in a minute\.",
       "L'application est occupée (un ajout ou une vérification est en cours). Réessayez dans une minute."),
    _p(r"The restore failed; Settings -> Logs has the details\. The data from before it is in the safety backup in the data folder\.",
       "La restauration a échoué; les détails sont dans Paramètres → Journal. Les données d'avant sont dans la sauvegarde de sécurité du dossier de données."),
    _p(r"A restore was interrupted and the app can't tell which photos belong with the library, so it stays closed\. The log \(docker logs open-the-pantry\) names the folders and what to do; restart the app once they're sorted out\.",
       "Une restauration a été interrompue et l'application ne peut pas savoir quelles photos vont avec la bibliothèque : elle reste donc fermée. Le journal (docker logs open-the-pantry) nomme les dossiers et ce qu'il faut faire; redémarrez l'application une fois que c'est réglé."),
    _p(r"A restore stopped after the library had been replaced and couldn't finish\. Restart the app \(docker compose restart\): it finishes the restore when it starts\. The library from before is in the safety backup \(restore-safety-\*\.zip\) in the data folder\.",
       "Une restauration s'est arrêtée après le remplacement de la bibliothèque et n'a pas pu se terminer. Redémarrez l'application (docker compose restart) : elle termine la restauration au démarrage. La bibliothèque d'avant est dans la sauvegarde de sécurité (restore-safety-*.zip) du dossier de données."),
    _p(r"Restored from a backup: enter the email password again \(this server's encryption key can't read the one in the backup\)\.",
       "Restauré à partir d'une sauvegarde : entrez de nouveau le mot de passe du courriel (la clé de chiffrement de ce serveur ne peut pas lire celui de la sauvegarde)."),
    _p(r"^File too large\.$", "Fichier trop volumineux."),
    _p(r"^Request too large\.$", "Requête trop volumineuse."),
    _p(r"^The photo couldn't be copied\. Nothing was changed\.$", "La photo n'a pas pu être copiée. Rien n'a été modifié."),
    _p(r"The two recipes' notes together are longer than ([\d,]+) characters\. Keep one recipe's notes, or shorten them first\.",
       lambda m: f"Les notes des deux recettes dépassent ensemble {m.group(1).replace(',', ' ')} caractères. "
                 "Gardez les notes d'une seule recette, ou raccourcissez-les d'abord."),
    _p(r"Together these recipes have (\d+) tags; a recipe can have at most (\d+)\. Remove some tags first\.",
       r"Ensemble, ces recettes ont \1 étiquettes; une recette peut en avoir au plus \2. Retirez-en d'abord quelques-unes."),
    _p(r"This file is damaged or isn't a zip\.", "Ce fichier est endommagé ou n'est pas un zip."),
    _p(r"This JSON file is larger than 25 MB\.", "Ce fichier JSON dépasse 25 Mo."),
    _p(r"This file isn't JSON, a zip or a Paprika export\.", "Ce fichier n'est ni du JSON, ni un zip, ni une exportation Paprika."),
    _p(r"There is no schema\.org Recipe in this file\.", "Ce fichier ne contient aucune recette schema.org."),
    _p(r"No schema\.org Recipe in this file\.", "Aucune recette schema.org dans ce fichier."),
    _p(r"Couldn't read this Paprika recipe\.", "Impossible de lire cette recette Paprika."),
    _p(r"Couldn't read this JSON file\.", "Impossible de lire ce fichier JSON."),
    _p(r"No recipes found in this zip \(schema\.org \.json files or a Paprika export\)\.",
       "Aucune recette trouvée dans ce zip (fichiers .json schema.org ou exportation Paprika)."),
    _p(r"This archive has (\d+) files; the limit is (\d+)\.", r"Cette archive contient \1 fichiers; la limite est \2."),
    _p(r"This archive has more than (\d+) files; the limit is (\d+)\.", r"Cette archive contient plus de \1 fichiers; la limite est \2."),
    _p(r"This archive unpacks to more than 2 GB\.", "Cette archive dépasse 2 Go une fois décompressée."),
    _p(r"More than (\d+) recipes in one file; the rest were left out\.", r"Plus de \1 recettes dans un fichier; les autres ont été laissées de côté."),
    _p(r"Could not build the PDF archive\.", "Impossible de créer l'archive PDF."),

    # Encryption and email settings
    _p(r"An encryption key is already set up\.", "Une clé de chiffrement est déjà configurée."),
    _p(r"Couldn't write the key file to the data folder\. Check that the folder is writable\.",
       "Impossible d'écrire le fichier de clé dans le dossier de données. Vérifiez que le dossier est "
       "accessible en écriture."),
    _p(r"The password wasn't saved\. (\w+) is set in your compose file but isn't a valid key\. "
       r"Fix or remove that line, then restart the container\.",
       r"Le mot de passe n'a pas été enregistré. \1 est défini dans votre fichier compose, mais ce n'est "
       r"pas une clé valide. Corrigez ou supprimez cette ligne, puis redémarrez le conteneur."),
    _p(r"The password wasn't saved\. Email passwords are stored encrypted, and no encryption key is set up "
       r"yet\. Use \"Set up encryption\" at the top of the email settings, then save again\.",
       "Le mot de passe n'a pas été enregistré. Les mots de passe de courriel sont conservés chiffrés, et "
       "aucune clé de chiffrement n'est encore configurée. Utilisez « Configurer le chiffrement » en haut "
       "des paramètres de courriel, puis enregistrez de nouveau."),
    _p(r"No encryption key is set up, so the saved email password can't be read\. If you moved or restored "
       r"the data folder, bring encryption\.key with it \(or set (\w+) to the same key as before\)\.",
       r"Aucune clé de chiffrement n'est configurée; le mot de passe de courriel enregistré ne peut donc pas "
       r"être lu. Si vous avez déplacé ou restauré le dossier de données, apportez aussi encryption.key "
       r"(ou donnez à \1 la même clé qu'avant)."),
    _p(r"encryption\.key in the data folder doesn't contain a valid key \(it may be empty or damaged\)\. "
       r"Put back the copy it came from\. If that's not possible, delete the file, then use "
       r"\"Set up encryption\" and enter the password again\.",
       "encryption.key, dans le dossier de données, ne contient pas de clé valide (le fichier est peut-être "
       "vide ou endommagé). Remettez la copie d'origine. Si c'est impossible, supprimez le fichier, "
       "puis utilisez « Configurer le chiffrement » et entrez le mot de passe à nouveau."),
    _p(r"The password wasn't saved\. (?=encryption\.key)", "Le mot de passe n'a pas été enregistré. "),
    _p(r"The saved email password can't be read\. ", "Le mot de passe de courriel enregistré ne peut pas être lu. "),
    _p(r"Stored credential could not be decrypted -- the encryption key may have changed since it was "
       r"saved\. Re-enter email credentials in Settings\.",
       "Le mot de passe conservé n'a pas pu être déchiffré : la clé de chiffrement a peut-être changé "
       "depuis. Entrez de nouveau les identifiants de courriel dans les Paramètres."),
    _p(r"Changing the mail server or username clears the saved password\. Enter the password again to keep "
       r"email ingest enabled\.",
       "Changer le serveur de courriel ou le nom d'utilisateur efface le mot de passe enregistré. Entrez de "
       "nouveau le mot de passe pour garder la réception par courriel activée."),
    _p(r"IMAP host, username, and a password are all required before enabling email ingest\.",
       "Le serveur IMAP, le nom d'utilisateur et un mot de passe sont requis avant d'activer la réception "
       "par courriel."),
    _p(r"Fill in IMAP host, SMTP host, username, and password first\.",
       "Remplissez d'abord le serveur IMAP, le serveur SMTP, le nom d'utilisateur et le mot de passe."),
    _p(r"Set a notification email address first\.", "Indiquez d'abord une adresse de courriel pour les avis."),

    # Email test
    _p(r"Sending: OK -- a \[TEST\] email went to (\S+)\.", r"Envoi : OK. Un courriel [TEST] a été envoyé à \1."),
    _p(r"Sending \(SMTP\) failed: ", "L'envoi (SMTP) a échoué : "),
    _p(r"Reading: OK -- logged in to the inbox\.", "Lecture : OK. Connexion à la boîte de réception réussie."),
    _p(r"Reading \(IMAP\) failed: ", "La lecture (IMAP) a échoué : "),
    _p(r"Check that the test email arrived\.", "Vérifiez que le courriel de test est bien arrivé."),
    _p(r"Recipes can still be ingested; only the result notifications can't be sent until sending works\.",
       "Les recettes peuvent quand même être reçues; seuls les avis de résultat ne peuvent pas être envoyés "
       "tant que l'envoi ne fonctionne pas."),

    _p(r"Could not connect/login to (SMTP|IMAP) \((\S+), implicit TLS\): ",
       r"Connexion ou authentification \1 impossible (\2, TLS implicite) : "),
    _p(r"Could not connect/login to (SMTP|IMAP) \((\S+), STARTTLS\): ",
       r"Connexion ou authentification \1 impossible (\2, STARTTLS) : "),

    # Share -> Email PDF
    _p(r"Sending email isn't set up\. Fill in the SMTP host, username and password under Settings → Email ingest\.",
       "L'envoi de courriels n'est pas configuré. Remplissez le serveur SMTP, le nom d'utilisateur et le mot "
       "de passe dans Paramètres → Réception par courriel."),
    _p(r"Add at least one recipient\.", "Ajoutez au moins un destinataire."),
    _p(r"At most (\d+) recipients at a time\.", r"Au plus \1 destinataires à la fois."),
    _p(r'"(.*)" isn\'t an email address\.', r"« \1 » n'est pas une adresse courriel."),
    _p(r"That's (\d+) recipe emails in the last hour; the limit is (\d+)\. Try again later\.",
       r"Ça fait \1 courriels de recettes dans la dernière heure; la limite est de \2. Réessayez plus tard."),
    _p(r"The email wasn't sent: ", "Le courriel n'a pas été envoyé : "),
    _p(r"Couldn't build the PDF\.", "Impossible de créer le PDF."),

    # Settings -> HTTPS (https_setup.py)
    _p(r"Enter a name like pantry\.example\.com\.", "Entrez un nom comme pantry.example.com."),
    _p(r"Enter this server's IPv4 address on your network, e\.g\. 192\.168\.1\.20\.",
       "Entrez l'adresse IPv4 de ce serveur sur votre réseau, p. ex. 192.168.1.20."),
    _p(r"Enter an email address for Let's Encrypt\.", "Entrez une adresse courriel pour Let's Encrypt."),
    _p(r"The port must be between 1 and 65535\.", "Le port doit être entre 1 et 65535."),
    _p(r"Settings → HTTPS needs these in \.env next to docker-compose\.yml: (.+?)\. Add them, then restart the app\.",
       r"Paramètres → HTTPS a besoin de ceci dans .env, à côté de docker-compose.yml : \1. Ajoutez-les, "
       r"puis redémarrez l'application."),
    _p(r"Add PANTRY_DOMAIN=(\S+) to \.env next to docker-compose\.yml, then restart the app\. "
       r"It's the only name this page can set up\.",
       r"Ajoutez PANTRY_DOMAIN=\1 à .env, à côté de docker-compose.yml, puis redémarrez l'application. "
       r"C'est le seul nom que cette page peut configurer."),
    _p(r"This page can only set up (\S+), the name in PANTRY_DOMAIN in \.env\. To use another name, "
       r"change it there and restart the app\.",
       r"Cette page ne peut configurer que \1, le nom indiqué dans PANTRY_DOMAIN dans .env. Pour utiliser "
       r"un autre nom, changez-le là et redémarrez l'application."),
    _p(r"Enter this server's address on your home network or VPN, e\.g\. 192\.168\.1\.20\. "
       r"Internet addresses aren't accepted\.",
       "Entrez l'adresse de ce serveur sur votre réseau domestique ou votre RPV, p. ex. 192.168.1.20. "
       "Les adresses Internet ne sont pas acceptées."),
    _p(r"(\d+) certificates were requested in the last 7 days; Let's Encrypt allows (\d+) a week for the "
       r"same name\. Try again after (\S+ \S+) UTC\.",
       r"\1 certificats ont été demandés dans les 7 derniers jours; Let's Encrypt en permet \2 par semaine "
       r"pour le même nom. Réessayez après le \3 UTC."),
    _p(r"HTTPS setup is already running\.", "La configuration HTTPS est déjà en cours."),
    _p(r"Set up HTTPS first\.", "Configurez d'abord HTTPS."),
    _p(r"Couldn't reach cPanel at (\S+): ", r"Impossible de joindre cPanel à \1 : "),
    _p(r"cPanel refused the login\. Check CPANEL_USERNAME and CPANEL_TOKEN in \.env\.",
       "cPanel a refusé la connexion. Vérifiez CPANEL_USERNAME et CPANEL_TOKEN dans .env."),
    _p(r"cPanel answered with HTTP (\d+)\.", r"cPanel a répondu avec le code HTTP \1."),
    _p(r"cPanel's answer wasn't JSON\. Check CPANEL_BASE_URL \(e\.g\. https://host:2083\)\.",
       "La réponse de cPanel n'était pas du JSON. Vérifiez CPANEL_BASE_URL (p. ex. https://hote:2083)."),
    _p(r"cPanel refused the request: ", "cPanel a refusé la demande : "),
    _p(r"The cPanel username can only have letters, digits, dots, dashes, underscores and @\.",
       "Le nom d'utilisateur cPanel ne peut contenir que des lettres, des chiffres, des points, des tirets, "
       "des traits de soulignement et @."),
    _p(r"The API token can't contain spaces, line breaks or colons: copy it again from cPanel → Manage API Tokens\.",
       "Le jeton d'API ne peut pas contenir d'espaces, de sauts de ligne ni de deux-points : copiez-le de nouveau "
       "dans cPanel → Manage API Tokens."),
    _p(r"The cPanel username or API token has characters they can't contain\. Check them in Settings → HTTPS \(or \.env\)\.",
       "Le nom d'utilisateur ou le jeton d'API cPanel contient des caractères interdits. Vérifiez-les dans "
       "Paramètres → HTTPS (ou .env)."),
    _p(r"This cPanel account doesn't have a DNS zone containing (\S+)\.",
       r"Ce compte cPanel n'a pas de zone DNS contenant \1."),
    _p(r"Use a name under (\S+), like pantry\.(\S+), not the domain itself\.",
       r"Utilisez un nom sous \1, comme pantry.\2, et non le domaine lui-même."),
    _p(r"Couldn't read the zone's serial number from cPanel\.",
       "Impossible de lire le numéro de série de la zone dans cPanel."),
    _p(r"(\S+) already has a (CNAME|AAAA) record in cPanel\. Choose a name that isn't in use, or remove that record first\.",
       r"\1 a déjà un enregistrement \2 dans cPanel. Choisissez un nom inutilisé, ou supprimez d'abord cet enregistrement."),
    _p(r"(\S+) has more than one A record in cPanel\. Leave one, or choose another name\.",
       r"\1 a plus d'un enregistrement A dans cPanel. Gardez-en un seul, ou choisissez un autre nom."),
    _p(r"(\S+) already points to (\S+)\. Choose a name that isn't in use, or change that record in cPanel yourself\.",
       r"\1 pointe déjà vers \2. Choisissez un nom inutilisé, ou modifiez vous-même cet enregistrement dans cPanel."),
    _p(r"The DNS record didn't appear on your domain's name servers within (\d+) minutes\. Try again in a few minutes\.",
       r"L'enregistrement DNS n'est pas apparu sur les serveurs de noms de votre domaine en \1 minutes. "
       r"Réessayez dans quelques minutes."),
    _p(r"Let's Encrypt didn't offer a DNS challenge\.", "Let's Encrypt n'a pas proposé de vérification DNS."),
    _p(r"Let's Encrypt didn't issue the certificate: ", "Let's Encrypt n'a pas émis le certificat : "),
    _p(r"The certificate is ready, but the app couldn't listen on port (\d+)\.",
       r"Le certificat est prêt, mais l'application n'a pas pu écouter sur le port \1."),
    _p(r"^Unexpected error: ", "Erreur inattendue : "),
    _p(r"^Starting…$", "Démarrage…"),
    _p(r"^Checking the cPanel login…$", "Vérification de la connexion cPanel…"),
    _p(r"^Pointing (\S+) at (\S+)…$", r"Association de \1 à \2…"),
    _p(r"^Asking Let's Encrypt for a certificate…$", "Demande d'un certificat à Let's Encrypt…"),
    _p(r"^Adding the temporary DNS record…$", "Ajout de l'enregistrement DNS temporaire…"),
    _p(r"^Waiting for the DNS record to appear…$", "Attente de l'enregistrement DNS…"),
    _p(r"^Let's Encrypt is checking the record…$", "Let's Encrypt vérifie l'enregistrement…"),
    _p(r"^Starting HTTPS…$", "Démarrage de HTTPS…"),

    # Connection diagnosis (email_client._diagnose_suffix)
    _p(r" -- Diagnosis: can't open a connection to (\S+) on port (\d+) from the container at all\. The app's "
       r"settings aren't the problem; a firewall, your ISP, or the mail host is blocking that port from your "
       r"network\. Try the other port your host lists \(587 for SMTP, 143 for IMAP\), or check the host's "
       r"docs for IP restrictions\.",
       r" -- Diagnostic : impossible d'ouvrir une connexion vers \1 sur le port \2 depuis le conteneur. Les "
       r"paramètres de l'application ne sont pas en cause : un pare-feu, votre fournisseur Internet ou "
       r"l'hébergeur de courriel bloque ce port depuis votre réseau. Essayez l'autre port indiqué par votre "
       r"hébergeur (587 pour SMTP, 143 pour IMAP), ou consultez sa documentation sur les restrictions "
       r"d'adresses IP."),
    _p(r" -- Diagnosis: port (\d+) expects TLS immediately, but the app used STARTTLS\.",
       r" -- Diagnostic : le port \1 attend TLS dès la connexion, mais l'application a utilisé STARTTLS."),
    _p(r" -- Diagnosis: port (\d+) is a STARTTLS port \(the server greets in plain text first\), but the app "
       r"expected TLS immediately\.",
       r" -- Diagnostic : le port \1 est un port STARTTLS (le serveur répond d'abord en clair), mais "
       r"l'application attendait TLS dès la connexion."),
    _p(r" -- Diagnosis: (\S+) has TLS, but its certificate doesn't verify for that hostname\. Use the exact "
       r"server name from the certificate \(shared hosts often want their own name, e\.g\. the server's "
       r"hostname rather than mail\.yourdomain\), or ask the host\.",
       r" -- Diagnostic : \1 utilise TLS, mais son certificat ne correspond pas à ce nom d'hôte. Utilisez "
       r"le nom de serveur exact du certificat (les hébergements partagés veulent souvent leur propre nom, "
       r"p. ex. le nom du serveur plutôt que mail.votredomaine), ou renseignez-vous auprès de l'hébergeur."),
    _p(r" -- Diagnosis: (\S+) speaks TLS, but the handshake failed for a reason other than the certificate "
       r"\(often a very old server with no TLS version in common\)\. Try the host's other port, or check its "
       r"TLS settings\.",
       r" -- Diagnostic : \1 utilise TLS, mais la négociation a échoué pour une autre raison que le "
       r"certificat (souvent un serveur très ancien sans version de TLS en commun). Essayez l'autre port de "
       r"l'hébergeur, ou vérifiez ses réglages TLS."),
    _p(r" -- Diagnosis: (\S+) accepts the connection but never answers\. Usually a firewall or proxy in "
       r"between, or the wrong port\.",
       r" -- Diagnostic : \1 accepte la connexion mais ne répond jamais. Habituellement un pare-feu ou un "
       r"proxy entre les deux, ou le mauvais port."),

    # Inbox scan
    _p(r"A scan is already running\. Try again in a moment\.",
       "Une vérification est déjà en cours. Réessayez dans un moment."),
    _p(r"Email ingest is disabled\.", "La réception par courriel est désactivée."),
    _p(r"Email ingest is not fully configured\.", "La réception par courriel n'est pas entièrement configurée."),
    _p(r"The saved password couldn't be decrypted: ", "Le mot de passe enregistré n'a pas pu être déchiffré : "),
    _p(r"Couldn't connect to the inbox: ", "Impossible de se connecter à la boîte de réception : "),
    _p(r"^Could not connect: ", "Connexion impossible : "),
    _p(r"The result email couldn't be sent \(sending isn't working -- use Send test email to see why\)\. "
       r"It stays queued and goes out once sending works\.",
       "Le courriel de résultat n'a pas pu être envoyé (l'envoi ne fonctionne pas; utilisez « Envoyer un "
       "courriel de test » pour savoir pourquoi). Il reste en attente et partira dès que l'envoi fonctionnera."),
    _p(r"The result email couldn't be sent: ", "Le courriel de résultat n'a pas pu être envoyé : "),
    _p(r'^IGNORED: "(.*)" from (.*): sender isn\'t on the allowed list\.$',
       r"IGNORÉ : « \1 » de \2 : l'expéditeur n'est pas dans la liste autorisée."),
    _p(r"^IGNORED: an email from (.*): sender isn't on the allowed list\.$",
       r"IGNORÉ : un courriel de \1 : l'expéditeur n'est pas dans la liste autorisée."),
    _p(r"email can't be read: its parts are nested more than (\d+) levels deep",
       r"courriel illisible : ses parties sont imbriquées sur plus de \1 niveaux"),
    _p(r"email can't be read: its parts are nested too deeply", "courriel illisible : ses parties sont trop imbriquées"),
    _p(r"The address's host isn't a valid name\.", "Le nom d'hôte de l'adresse n'est pas valide."),
    _p(r"The settings password file \(admin-password\.json\) is damaged\. Delete it from the data folder to set a new password; the email password and HTTPS are then cleared, as after any reset\.",
       "Le fichier du mot de passe des paramètres (admin-password.json) est endommagé. Supprimez-le du dossier de données pour créer un nouveau mot de passe; le mot de passe de courriel et HTTPS sont alors effacés, comme après toute réinitialisation."),
    _p(r"^FAILED: ", "ÉCHEC : "),
    _p(r"^OK: ", "OK : "),
    _p(r' \(from "(.*?)", via PDF attachment\)(?=$| -- )', r" (de « \1 », par la pièce jointe PDF)"),
    _p(r' \(from "(.*?)", via image attachment\)(?=$| -- )', r" (de « \1 », par la pièce jointe image)"),
    _p(r' \(from "(.*?)", via document attachment\)(?=$| -- )', r" (de « \1 », par le document joint)"),
    _p(r' \(from "(.*?)", via the link (\S+) in the body\)(?=$| -- )', r" (de « \1 », par le lien \2 dans le corps)"),
    _p(r' \(from "(.*?)", via email body text\)(?=$| -- )', r" (de « \1 », par le texte du corps du courriel)"),
    _p(r" \(left unread; the next scan will retry it\)",
       " (laissé non lu; la prochaine vérification réessaiera)"),
    _p(r"\(unknown subject\)", "(objet inconnu)"),

    # Pages that didn't give a whole recipe (url_ingest)
    _p(r"Couldn't find a recipe on this page\.", "Aucune recette trouvée sur cette page."),
    _p(r"This page didn't give a complete recipe \(no ingredients or steps found\)\.",
       "Cette page ne donne pas une recette complète (aucun ingrédient ni étape trouvés)."),
    _p(r"This page didn't give a complete recipe \(no ingredients found\)\.",
       "Cette page ne donne pas une recette complète (aucun ingrédient trouvé)."),
    _p(r"This page didn't give a complete recipe \(no steps found\)\.",
       "Cette page ne donne pas une recette complète (aucune étape trouvée)."),
    _p(r" Save the page as a PDF and add that instead\.", " Enregistrez la page en PDF et ajoutez-la plutôt."),
    _p(r" To add it, save the page as a PDF and email that as an attachment, with the same word in the subject\.",
       " Pour l'ajouter, enregistrez la page en PDF et envoyez-la par courriel en pièce jointe, avec le même mot "
       "dans l'objet."),

    # A PDF or photo that gave only part of a recipe (completeness)
    _p(r"This PDF didn't give a complete recipe \(no ", "Ce PDF ne donne pas une recette complète (aucun "),
    _p(r"This document didn't give a complete recipe \(no ", "Ce document ne donne pas une recette complète (aucun "),
    _p(r"This image didn't give a complete recipe \(no ", "Cette image ne donne pas une recette complète (aucun "),
    _p(r"These images didn't give a complete recipe \(no ", "Ces images ne donnent pas une recette complète (aucun "),
    _p(r"body text: only part of a recipe \(no ", "texte du corps : seulement une partie d'une recette (aucun "),
    _p(r": only part of a recipe \(no ", " : seulement une partie d'une recette (aucun "),
    # The three lines above leave "(aucun ingredients ... found)": these
    # finish that half-translated text. "aucun" never comes from English.
    _p(r"\(aucun ingredients or steps found\)", "(aucun ingrédient ni étape trouvés)"),
    _p(r"\(aucun ingredients found\)", "(aucun ingrédient trouvé)"),
    _p(r"\(aucun steps found\)", "(aucune étape trouvée)"),
    _p(r" Add it on its own from screenshots of the recipe \(Screenshot/Photo\), or enter it by hand\.",
       " Ajoutez la recette seule, à partir de captures d'écran de la recette (Capture d'écran/photo), ou saisissez-la à la main."),
    _p(r" If the PDF or photo stops before the recipe card, send one that includes it\. Otherwise add the "
       r"recipe in the app, from screenshots or by hand\.",
       " Si le PDF ou la photo s'arrête avant la fiche recette, envoyez-en un qui l'inclut. Sinon, ajoutez la "
       "recette dans l'application, à partir de captures d'écran ou à la main."),

    # A site that refused the app (url_ingest.SiteRefusedError)
    _p(r"(\S+) refused the request \(HTTP (\d+)\)\. Sites with a bot check do this; save the page as a PDF "
       r"or take a screenshot, and add that instead\.",
       r"\1 a refusé la demande (HTTP \2). Les sites protégés contre les robots font ça; enregistrez la page en "
       r"PDF ou faites une capture d'écran, et ajoutez-la plutôt."),
    _p(r"(\S+) answered with HTTP (\d+)\.", r"\1 a répondu avec le code HTTP \2."),
    _p(r"The app is busy with another change\. Try again in a moment\.",
       "L'application est occupée par une autre modification. Réessayez dans un instant."),
    # A site that couldn't be reached (url_ingest.SiteUnreachableError)
    _p(r"(\S+) didn't answer within (\d+) seconds; some sites only answer web browsers\. Save the page as a PDF "
       r"or take a screenshot, and add that instead\.",
       r"\1 n'a pas répondu en \2 secondes; certains sites ne répondent qu'aux navigateurs web. Enregistrez la page "
       r"en PDF ou faites une capture d'écran, et ajoutez-la plutôt."),
    _p(r"(\S+)'s security certificate couldn't be verified, so the page wasn't fetched\.",
       r"Le certificat de sécurité de \1 n'a pas pu être vérifié; la page n'a pas été récupérée."),
    _p(r"Couldn't connect to (\S+)\. Check the address, or try again later\.",
       r"Impossible de se connecter à \1. Vérifiez l'adresse, ou réessayez plus tard."),
    _p(r"(\S+) couldn't be reached\. Try again later\.", r"\1 est injoignable. Réessayez plus tard."),
    _p(r" -- no steps were found; check the recipe", " -- aucune étape trouvée; vérifiez la recette"),
    _p(r" -- already in your library; not saved again", " -- déjà dans votre bibliothèque; pas enregistrée de nouveau"),
    _p(r" -- a recipe with this title was already in your library",
       " -- une recette de ce titre était déjà dans votre bibliothèque"),
    _p(r": the scan couldn't be read reliably \(text recognition confidence (\d+)%\)",
       r" : le document numérisé n'a pas pu être lu de façon fiable (fiabilité de la reconnaissance \1 %)"),
    _p(r": the photo couldn't be read reliably \(text recognition confidence (\d+)%\); a sharper, straight-on "
       r"photo or the typed text works better",
       r" : la photo n'a pas pu être lue de façon fiable (fiabilité de la reconnaissance \1 %); une photo plus "
       r"nette, prise de face, ou le texte tapé fonctionne mieux"),

    # Why an email produced no recipe (email_processing)
    _p(r"Could not read email content: ", "Impossible de lire le contenu du courriel : "),
    _p(r"Could not read PDF attachment: ", "Impossible de lire la pièce jointe PDF : "),
    _p(r"Could not read image attachment: ", "Impossible de lire la pièce jointe image : "),
    _p(r"Could not read document attachment: ", "Impossible de lire le document joint : "),
    _p(r": not a Word, text or Markdown file(?=[;.]|$)", " : pas un fichier Word, texte ou Markdown"),
    _p(r": over the (\d+) MB limit(?=[;.]|$)", r" : plus de \1 Mo"),
    _p(r": couldn't be read(?=[;.]|$)", " : illisible"),
    _p(r"No recipe found\. Tried: ", "Aucune recette trouvée. Essais : "),
    _p(r"no PDF, document, photo or link in the email(?=[;.]|$)", "aucun PDF, document, photo ni lien dans le courriel"),
    # Attachments passed over, listed in the result (Claude review of 0228:
    # not only in the log, as 0226 said).
    _p(r": not a supported image \(JPEG, PNG, GIF or WebP\)(?=[;.]|$)",
       " : pas une image prise en charge (JPEG, PNG, GIF ou WebP)"),
    _p(r": (\d+)x(\d+), too small to be a recipe photo(?=[;.]|$)",
       r" : \1x\2, trop petite pour être une photo de recette"),
    _p(r": (\S+) isn't a PDF, Word, text or Markdown file, or an image(?=[;.]|$)",
       r" : \1 n'est ni un fichier PDF, Word, texte ou Markdown, ni une image"),
    _p(r": a larger photo was used instead(?=[;.]|$)", " : une photo plus grande a été utilisée à la place"),
    _p(r": not a valid PDF, or over the size limit", " : PDF invalide, ou trop volumineux"),
    _p(r": no ingredient or step lines found in its text", " : aucune ligne d'ingrédient ou d'étape dans son texte"),
    _p(r": not a supported image \((.+?)\), or over the size limit",
       r" : image non prise en charge (\1), ou trop volumineuse"),
    _p(r": text recognition found no ingredient or step lines",
       " : la reconnaissance de texte n'a trouvé aucune ligne d'ingrédient ou d'étape"),
    _p(r"(\d+) links in the body; at most (\d+) are followed",
       r"\1 liens dans le corps; au plus \2 sont suivis"),
    _p(r"(\d+) footer or social link\(s\) not followed",
       r"\1 lien(s) de bas de courriel ou de réseau social non suivi(s)"),
    _p(r"(\d+) link\(s\) to your own email domain not followed",
       r"\1 lien(s) vers le domaine de votre propre adresse courriel non suivi(s)"),
    _p(r"(\d+) link\(s\) not tried: at most (\d+) are followed in one email",
       r"\1 lien(s) non essayé(s) : au plus \2 sont suivis par courriel"),
    _p(r"(\d+) link\(s\) not tried: the email reached the (\d+)-minute limit\. Send them again\.",
       r"\1 lien(s) non essayé(s) : le courriel a atteint la limite de \2 minutes. Renvoyez-les."),
    _p(r" To add it, save the page as a PDF and email that as an attachment\.$",
       " Pour l'ajouter, enregistrez la page en PDF et envoyez-la en pièce jointe."),
    _p(r" — a link to your own email domain$", " — un lien vers le domaine de votre propre adresse courriel"),
    _p(r" — a footer or social link$", " — un lien de bas de courriel ou de réseau social"),
    _p(r"(\d+) more footer or social link\(s\)$", r"\1 autre(s) lien(s) de bas de courriel ou de réseau social"),
    _p(r"\blink (\S+) — ", r"lien \1 — "),
    _p(r"body text: no ingredient or step lines", "texte du corps : aucune ligne d'ingrédient ou d'étape"),
    _p(r"body: empty", "corps : vide"),
    _p(r"Learning is turned off\.", "L'apprentissage est désactivé."),
    _p(r"Training is already running\.", "Un entraînement est déjà en cours."),
]


TRANSLATE_MAX_CHARS = 2_000


def translate(text, lang: str | None = None):
    """A message in the request's (or the given) language. Non-strings and
    English pass through unchanged."""
    if not isinstance(text, str) or (lang or current_lang.get()) != "fr":
        return text
    # A message this long quotes outside text (an email's subject, its
    # links); the patterns starting with (\S+) took 0.8 s on a 4,000-character
    # word, on the event loop (review of 0169). Left in English.
    if len(text) > TRANSLATE_MAX_CHARS:
        return text
    return _to_french(text)


@functools.lru_cache(maxsize=4096)
def _to_french(text: str) -> str:
    """All the patterns, in order. Remembered (review-0316 #8): messages
    repeat (a Feeds page of posts whose recipe couldn't be read sends one
    reason a hundred times), and each costs the 332 patterns on the event
    loop: a 2,500-item answer went from 155 ms to 3 ms."""
    for pattern, french in _FR_PATTERNS:
        text = pattern.sub(french, text)
    return text


# Fields of a JSON response that hold messages for people to read. Every
# error's "detail" goes through here, whatever its status (400, 413, the
# 429 for a second batch...): an HTTPException(detail="...") in English is
# translated by these patterns on the way out (DeepSeek review of 0192).
MESSAGE_FIELDS = {"detail", "message", "messages", "error", "last_problem", "step", "last_error", "last_message",
                  "unreadable"}


def _translate_validation_error(item: dict, lang: str) -> dict:
    """One entry of a 422 "detail" list. Pydantic prefixes messages from our
    own validators with "Value error, "; that part is dropped in French."""
    msg = item.get("msg")
    if isinstance(msg, str):
        msg = re.sub(r"^Value error, ", "", msg)
        item = {**item, "msg": translate(msg, lang)}
    return item


def translate_payload(obj, lang: str):
    """Walks a decoded JSON body and translates the MESSAGE_FIELDS values
    (a string, or a list of strings) wherever they appear, and the "msg" of
    each validation error in a 422's "detail" list."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "detail" and isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
                out[k] = [_translate_validation_error(x, lang) for x in v]
            elif k in MESSAGE_FIELDS and isinstance(v, str):
                out[k] = translate(v, lang)
            elif k in MESSAGE_FIELDS and isinstance(v, list) and all(isinstance(x, str) for x in v):
                out[k] = [translate(x, lang) for x in v]
            else:
                out[k] = translate_payload(v, lang)
        return out
    if isinstance(obj, list):
        return [translate_payload(x, lang) for x in obj]
    return obj
