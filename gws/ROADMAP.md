# GWS — Roadmap (volume first)

Objectif : voir **toute** la commande publique et tous les projets financés compatibles avec une prod digitale lean, chaque jour.

## Phase 1 — Couverture (en cours)
- [x] TED (UE/EEE), BOAMP (FR, MAPA inclus), Find a Tender + Contracts Finder (UK), Banque mondiale
- [x] Projets financés : CORDIS Horizon, NSF, NIH RePORTER, UKRI GtR, USAspending (grants)
- [x] CanadaBuys
- [x] Connecteurs nationaux repris du moteur v2 (`legacy.py`) : BE e-Procurement, NL TenderNed, DE Bekanntmachungsservice,
      CH simap, AT, LU, IE eTenders, ES PLACSP, PT BASE, IT ANAC, DK, NO Doffin, FI Hilma, EE, LT, LV, PL BZP, CZ, SK,
      GR, CY, MT, UK Public Contracts Scotland + Proactis, QC SEAO, UNGM, ZA eTenders, AusTender
- [ ] SAM.gov (clé gratuite à mettre dans les secrets)
- [ ] CanadaBuys : refuse les robots (403) → demander l'accès / passer par le portail officiel, pas de contournement
- [ ] Recherche web d'appels d'offres privés : via une API de recherche officielle (Brave Search / Google Programmable Search, clé gratuite à fournir)
- [ ] NZ GETS (flux RSS public), Kohesio (exports CSV par pays sur kohesio.ec.europa.eu/services)
- [ ] À réparer : ES PLACSP (timeout), IT ANAC (0), AT (404), CY (fail-closed), UK PCS (timeout), UK Proactis (TLS), UNGM, ZA, AU
- [ ] US State & Local : portails des 50 États + grandes villes (BidNet, Periscope/Bonfire publics, OpenGov)
- [ ] NZ GETS, AU États (NSW eTendering, Vic, Qld), Canada provinces (MERX public, BC Bid, Alberta)
- [ ] Kohesio (FEDER/FSE), KEEP (Interreg), LIFE, Erasmus+ results, Creative Europe
- [ ] Belgique régional : Innoviris, VLAIO, FWO, SPW, FNRS ; 360Giving (UK) ; fondations US (ProPublica 990)
- [ ] Appels d'offres privés/associatifs : recherche web quotidienne « RFP website redesign », « request for proposals video », etc.
- [ ] Banques de dév. : ADB, AfDB, IDB, EBRD, UNDP, UNICEF, UNESCO

## Phase 2 — Qualification
- [x] Préfiltre multilingue gratuit
- [x] Tri DeepSeek (OpenCode Go) — **clé `OPENCODE_API_KEY` à ajouter**
- [x] Lecture DCE automatique (Atexo/PLACE OK)
- [ ] Connecteurs DCE par plateforme : achatpublic, AWS/marches-publics.info, safetender, e-marchespublics, eTenders IE,
      Hilma, TenderNed, BE e-Proc, Vergabe-DE ; comptes fournisseur créés par Walid une fois
- [ ] Plateformes à compte via navigateur (cookies de session réutilisés)

## Phase 3 — Exécution
- [ ] Shortlist quotidienne (issue GitHub + mail)
- [ ] Claude Code : brouillons de mémoire technique, DC1/DC2/DUME, BPU à partir du DCE
- [ ] Outreach projets financés : coordinateur + chargé de com, maquette gratuite, brouillons Gmail
- [ ] CRM : statut, relances, résultats d'attribution (taux de réussite par niche/pays)

## Phase 4 — Intelligence
- [ ] Historique des attributions (qui gagne, à quel prix) → niches rentables, sous-traitance auprès des titulaires
