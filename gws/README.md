# GWS v3 — lean opportunity engine

Remplace l'ancien moteur (dossier racine, laissé intact pour récupérer du code au besoin).

**Flux** : sources officielles → SQLite (`gws/data/gws.sqlite`, dédoublonné) → préfiltre mots-clés gratuit → tri DeepSeek (OpenCode Go) → digest `gws/out/latest.md` + une issue GitHub par jour.

Un seul workflow : `.github/workflows/gws-daily.yml` (tous les jours ~6h17, ou à la main via *Run workflow*).

## Sources actives
| clé | quoi | clé API |
|---|---|---|
| ted | Appels d'offres UE (TED) | non |
| uk_fts | Find a Tender (UK) | non |
| uk_cf | Contracts Finder (UK, petits marchés) | non |
| boamp | BOAMP (France, MAPA inclus) | non |
| worldbank | Banque mondiale | non |
| sam | SAM.gov (US fédéral) | `SAM_API_KEY` |
| cordis | Projets Horizon Europe qui démarrent | non |
| nsf | Bourses NSF (US) | non |

À ajouter : Kohesio, KEEP/Interreg, LIFE, e-Procurement BE, Innoviris/VLAIO, eTenders IE, CanadaBuys, SEAO, AusTender, GETS, UNGM, UKRI GtR, NIH RePORTER, USAspending, 360Giving, Prosjektbanken.

## Secrets à mettre (Settings → Secrets and variables → Actions)
- `OPENCODE_API_KEY` — clé OpenCode Go (DeepSeek V4 Flash). Sans elle : collecte + préfiltre seulement.
- `SAM_API_KEY` — optionnel, gratuit sur sam.gov.

## Statuts
Colonne `status` : new → shortlisted → contacted → applied → won/lost/ignored. Le digest ne montre que `new`.
