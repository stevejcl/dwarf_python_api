# Dwarf Draco : protocole de collecte

Objectif : récupérer ce qui manque à `dwarf_python_api` pour gérer le Draco.
Les étapes 1 à 4 sont les plus importantes. Chaque étape est utile seule : envoyez les résultats au fur et à mesure.

## Avant de commencer

- Un PC avec Bluetooth et Python 3.10 ou plus. Un téléphone **Android** pour l'étape 3.
- Mettez le Draco à l'horizontale, dégagé tout autour. **Jamais vers le Soleil.**
- Étapes 1, 2 et 4 : fermez complètement l'application DWARFLAB (une seule connexion à la fois).
- Notez la version du firmware, celle de l'application, et l'édition (Standard ou SHO).

Installation, à faire tant que le PC a Internet :

```
git clone https://github.com/stevejcl/dwarf_python_api
cd dwarf_python_api
python -m venv .venv
.venv\Scripts\activate            (Windows)
source .venv/bin/activate         (Mac / Linux)
pip install -r requirements.txt
```

Si `draco_probe.py` n'est pas déjà dans ce dossier `dwarf_python_api`, copiez-le dedans.

## Étape 1 : Bluetooth (5 min, rien ne bouge)

Draco allumé, à moins de 2 m du PC :

```
python draco_probe.py ble
```

Si le Draco n'est pas reconnu, `python draco_probe.py ble --list` affiche tous les appareils. Repérez-le, puis :

```
python draco_probe.py ble --name "NOM EXACT"
```

**À envoyer :** `probe_ble_….json`

## Étape 2 : réseau (5 min, rien ne bouge)

Connectez le PC au Wi-Fi du Draco (adresse habituelle `192.168.88.1`), ou au même réseau que lui (adresse visible dans l'application) :

```
python draco_probe.py net --ip 192.168.88.1
```

**À envoyer :** `probe_net_….json`

## Étape 3 : enregistrer l'application officielle (30 à 45 min)

C'est l'étape la plus utile : elle montre les commandes que l'application envoie au Draco.

1. Installez **PCAPdroid** (Play Store). Choisissez l'application DWARFLAB comme cible et « Fichier PCAP » comme destination.
2. Pour chaque capture ci-dessous : fermez DWARFLAB, **démarrez la capture, puis ouvrez DWARFLAB** et connectez-vous. Faites les actions dans l'ordre, avec **10 secondes entre chacune**, puis arrêtez la capture.
3. Notez l'heure de chaque action et la valeur choisie (exemple : `21:04:10 gain tele 60`).
4. Copiez le fichier sur le PC et réduisez-le :

```
python decode_pcap.py capture_A.pcap --filter
python decode_pcap.py capture_A.pcap
```

**À envoyer :** les fichiers `…_dwarf.pcap` et `.txt`, avec vos notes. N'envoyez pas la capture d'origine : elle peut contenir votre mot de passe Wi-Fi.

| Capture | Actions |
|---|---|
| **A. Photo** (jour) | Connexion ; une photo tele ; une photo grand angle ; exposition tele : auto, la plus courte, 1/30, la plus longue ; gain tele : minimum, 60, maximum ; mêmes réglages en grand angle ; autofocus |
| **B. Filtres** | En mode photo puis en mode astro : choisir chaque filtre proposé, un par un, en notant son nom exact (y compris ND solaire et dark s'ils apparaissent) |
| **C. Spécifique Draco** | Refroidissement : marche, changement de température, arrêt ; rotation du capteur, si l'application la propose ; binning ou résolution : chaque choix ; flats ; darks, avec et sans HDR ; guidage : marche, arrêt ; anti-enroulement du câble : marche, arrêt ; son de démarrage : marche, arrêt ; mode « ne pas déranger » : marche, arrêt ; tout autre réglage que vous ne connaissez pas des autres Dwarf |
| **D. Mouvements** | Joystick : gauche, droite, haut, bas, 2 s chacun ; puis ouverture et repli du tube, si l'application le propose |
| **E. Astro** (nuit) | Mode ciel profond ; exposition la plus courte, 15 s, la plus longue ; autofocus astro ; calibration ; GOTO sur M42 ou M31 ; empilement de 5 poses ; arrêt ; arrêt du suivi |
| **F. Astro grand angle** (nuit) | Empilement de 5 poses avec la caméra grand angle |

Pour C, passez ce que l'application ne propose pas, et notez-le. Laissez les flats et les darks se terminer avant l'action suivante. Si le guidage n'est proposé que pendant une session astro, faites-le pendant la capture E.

Pour A, B et E, ajoutez une **copie d'écran des listes** d'expositions, de gains et de filtres.

## Étape 4 : valeurs possibles dans chaque mode (10 min)

Le Draco donne lui-même, par HTTP, la liste des expositions, gains, filtres et autres réglages de chaque mode. Le script passe d'un mode à l'autre et enregistre ces listes complètes. Il ne prend aucune photo, mais **le Draco peut bouger** : gardez-le dégagé.

```
python draco_probe.py modes --ip 192.168.88.1
```

Le script crée un fichier `config.py` s'il n'existe pas. À la fin, il affiche une ligne par mode.

**À envoyer :** `probe_modes_….json`

## Étape 5 : fichiers produits

Après la capture E, prenez dans la mémoire du Draco le dossier de la session M42 ou M31.

**À envoyer :** la liste des fichiers du dossier, `shotsInfo.json` s'il existe, et **un seul** fichier FITS brut.

## Confidentialité

`draco_probe.py` masque les mots de passe, noms de Wi-Fi, numéro de série et coordonnées dans la partie HTTP. Les captures et les messages WebSocket peuvent encore contenir **votre position GPS** : envoyez tout en message privé, pas sur un forum ni dans une issue GitHub.

## Pour l'instant, à ne pas faire

N'utilisez pas `main_v3.py` ni les scripts d'horizon avec le Draco : leurs tables d'exposition et leurs angles moteur sont ceux des autres modèles.
