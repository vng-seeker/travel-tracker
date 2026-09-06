# myNautilus — Mode d'emploi

Bienvenue ! Cette application te permet de **stocker tes photos** dans un dossier privé, puis de **les partager** avec famille et amis via un simple lien protégé par mot de passe.

L'adresse du site : **https://photos.seek3r.com**

---

## 1. Se connecter

1. Ouvre **https://photos.seek3r.com** dans ton navigateur.
2. Tu arrives sur un écran de connexion.
3. Tape :
   - **Utilisateur** : `gaelle`
   - **Mot de passe** : (celui que Vincent t'a donné)
4. Clique sur **Se connecter**.

> Astuce : tu peux laisser ton navigateur retenir le mot de passe pour ne pas avoir à le retaper.

---

## 2. Créer un dossier (pour le mariage)

Sur l'écran d'accueil, tu vois tes dossiers existants (s'il y en a) et une grande tuile **« + Nouveau dossier »** :

1. Clique sur **+ Nouveau dossier**.
2. Remplis le formulaire :
   - **Nom** : par exemple « Mariage de Gaëlle »
   - **Pays / lieu** : le pays où ça s'est passé (ça aide pour la carte si tu veux la montrer plus tard)
   - **Dates** : tu peux mettre la date du mariage (pas obligatoire)
   - Les autres champs sont facultatifs, tu peux les laisser vides.
3. Clique sur **Créer**.

Tu arrives ensuite directement dans ton dossier vide, prête à ajouter des photos.

---

## 3. Ajouter des photos

Clique sur l'onglet **Ajouter** (icône ↑) en haut à droite.

### 3.1. Choisir le mode

Tout en haut, tu as un interrupteur **« Avec IA / Sans IA »**.

- **Sans IA** : recommandé pour toi. Les photos sont juste stockées et partagées, point.
- **Avec IA** : l'application analyse chaque photo (description, lieu, reconnaissance de visages). Plus joli pour un voyage, mais pas nécessaire pour partager des photos de mariage.

**→ Bascule sur « Sans IA »** avant d'uploader.

### 3.2. Uploader des photos une par une (petits lots)

- Glisse-dépose tes photos dans la grande zone pointillée
- OU clique dessus et sélectionne-les depuis ton ordinateur
- Formats acceptés : JPG, PNG, HEIC (iPhone), WEBP

### 3.3. Uploader un ZIP entier (recommandé pour gros volumes)

Si tu as **plusieurs centaines de photos**, le plus rapide est de tout mettre dans un fichier **ZIP** :

1. Sur ton ordinateur, sélectionne toutes les photos.
2. Clic droit → **Compresser** (Mac) ou **Envoyer vers > Dossier compressé** (Windows). Ça crée un fichier `.zip`.
3. Dans myNautilus, clique sur le bouton **« Sélectionner des fichiers .zip »**.
4. Choisis ton ZIP. Tu peux en sélectionner plusieurs en même temps.
5. L'upload démarre. Tu vois une barre par fichier avec :
   - Le nombre de Mo envoyés / total
   - La vitesse en Mo/s
   - Le temps restant estimé

**Important** :
- Les ZIPs peuvent faire **plusieurs Go**, pas de souci.
- Si ta connexion saute, l'upload **reprend tout seul** là où il s'était arrêté.
- Si tu **fermes l'onglet par accident**, ré-ouvre la page avec le même fichier ZIP, et l'upload **reprend** automatiquement.
- Tu peux **fermer l'onglet** une fois l'upload terminé : le traitement côté serveur continue tout seul.

### 3.4. Après l'upload

Quand la barre est à 100% et qu'apparaît « **Upload terminé — extraction côté serveur** » :
- Le serveur ouvre le ZIP et range les photos une à une dans ton dossier.
- Chaque photo apparaît avec une miniature en quelques secondes.
- Tu peux fermer l'onglet, ça continue automatiquement.

---

## 4. Préparer les téléchargements (pour la famille)

Pour que tes invités puissent **télécharger toutes les photos en un clic**, il faut d'abord les préparer.

1. Reviens dans ton dossier.
2. Dans la barre du haut, à droite du nom du dossier, clique sur **l'icône ↓ (téléchargement)**.
3. Tu vois deux formats :
   - **Format web (taille réduite)** : photos compressées (1920 px), légères, idéales pour les écrans.
   - **Format original** : les photos telles que tu les as uploadées (qualité maximale, plus lourd).
4. Clique sur **« Préparer »** pour chacun des deux formats (ou seulement le format que tu veux proposer).
5. La préparation prend quelques minutes selon le nombre de photos. Tu peux fermer l'onglet, ça continue.
6. Quand c'est prêt, tu vois « **Disponible** » avec la taille de l'archive.

> Tu pourras toujours « régénérer » plus tard si tu ajoutes/supprimes des photos.

---

## 5. Créer un lien de partage

C'est le lien que tu vas envoyer à la famille et aux amis.

1. Dans la barre du haut de ton dossier, clique sur **l'icône ⚭ (partage)**.
2. Une fenêtre s'ouvre. Clique sur **« Créer un nouveau lien »**.
3. Remplis :
   - **Libellé** : à toi de voir (ex. « Famille », « Amis »). Sert juste à te repérer.
   - **Mot de passe** : choisis-en un simple à partager (ex. `mariage2026`). **C'est important** : sans ça, n'importe qui qui a le lien peut voir les photos.
   - **Expiration** (optionnel) : tu peux faire expirer le lien après quelques semaines/mois. Laisse vide si tu ne veux pas de limite.
4. Clique sur **Créer**.
5. Un lien apparaît du type `https://photos.seek3r.com/s/aBcDef...`. Clique sur **Copier**.
6. Envoie ce lien **+ le mot de passe** à tes invités (par mail, WhatsApp, etc.).

### Ce que voient tes invités

Quand un invité ouvre le lien :
1. Il arrive sur un écran avec le nom du dossier et un champ « Mot de passe ».
2. Il tape le mot de passe que tu lui as donné → il accède à l'album.
3. Il peut **voir toutes les photos** (vue Journal ou vue Carte si tu as des photos géolocalisées).
4. Il peut **cliquer sur une photo** pour la voir en grand et naviguer avec les flèches.
5. Il peut **télécharger l'archive complète** (icône ↓ en haut à droite) en choisissant le format web ou original.

**Important** : tes invités ne peuvent rien modifier, juste regarder et télécharger. Ils ne voient pas non plus tes autres dossiers.

---

## 6. Gérer les liens de partage

Tu peux à tout moment revoir tes liens de partage (icône ⚭ sur le dossier) :
- Voir quand chaque lien a été utilisé la dernière fois
- **Révoquer** un lien : il devient immédiatement inutilisable, même pour les gens qui l'avaient déjà ouvert
- Créer plusieurs liens (par exemple un pour la famille, un pour les amis) — ça te permet d'en révoquer un sans gêner les autres

---

## 7. Trucs et astuces

- **L'upload prend longtemps ?** Normal pour un gros ZIP. Tu peux laisser tourner et revenir dans une heure, tout sera fait.
- **Je veux ajouter des photos plus tard ?** Aucun souci, retourne dans le dossier → onglet Ajouter → upload. Les archives de téléchargement seront marquées « à régénérer » et un clic suffira pour les remettre à jour.
- **Je veux supprimer une photo ?** Va dans l'onglet **Journal**, clique sur la photo, puis sur l'icône poubelle.
- **Je veux changer mon mot de passe ?** Sur l'écran d'accueil (la liste de tes dossiers), clique sur le bouton **« Comptes »** en haut à droite, puis sur l'icône clé à côté de ton nom.

---

## En cas de pépin

Si quelque chose ne marche pas comme attendu, appelle Vincent — il connaît bien l'application.

Bons souvenirs !
