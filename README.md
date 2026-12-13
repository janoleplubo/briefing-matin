# Briefing du matin

Chaque nuit, GitHub Actions :
1. récupère des données gratuites (météo Open-Meteo, flux RSS d'actualité, Yahoo Finance, CoinGecko, Nominis, Wikipédia) ;
2. fait rédiger un script d'environ 11 minutes par Gemini ;
3. le fait lire par une voix d'animateur (Gemini TTS) ;
4. publie `briefing.m4a` et `briefing.txt` sur GitHub Pages.

- Lancer à la main : onglet **Actions** → *Briefing du matin* → **Run workflow**.
- Changer de voix : *Settings → Secrets and variables → Actions → Variables* → `VOICE` (ex. `Puck`, `Charon`, `Fenrir`, `Orus`, `Kore`).
- `history.json` garde les sujets, les actions, les actus et les initiatives déjà traités (le mot du jour a été retiré le 13/12/2026).

## Musique d'intro
Chaque matin, un morceau disco-funk/house tiré au hasard dans `music/` ouvre le briefing : elle dure pile 1 min 05 (montée douce, fondu de sortie sur les 4 dernières secondes), puis la voix démarre : en sautant deux fois 30 secondes, on tombe juste avant la voix.
Morceaux de **Kevin MacLeod (incompetech.com)**, sous licence Creative Commons Attribution 4.0 : http://creativecommons.org/licenses/by/4.0/
