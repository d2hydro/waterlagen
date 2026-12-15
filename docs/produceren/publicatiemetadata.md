---
editorial_status: ai
---

# Publicatiemetadata lezen

`METADATA.jsonld` beschrijft één landelijke laagversie voor catalogi en
afnemers. Het record gebruikt DCAT-AP-NL 3.0 van 26 mei 2025 boven op
DCAT-AP 3.0.0. De dataset-URI bevat de laag en versie. Onder
`dcat:distribution` staan de downloadlinks naar de hoofdbestanden. Onder
`dct:relation` staan de controlekaart, legenda’s, rechten en overige
begeleidende bestanden. [Vastgesteld DCAT-AP-NL-profiel](https://docs.geostandaarden.nl/dcat/def-st-dcat-ap-nl30-20250526/)

`PROVENANCE.json` koppelt de definitieve bestanden aan de werkelijk gebruikte
bronnen, de originele productiehashes, de gebruikte releases en de
[vastgestelde rechten](publicatierechten.md). Een bestand kan na opname van
metadata een nieuwe hash hebben. De oorspronkelijke productiehash blijft
beschikbaar voor herkomstcontrole. De codetabel wordt ongewijzigd overgenomen.
De metadata bevatten de SHA-256 van het definitieve provenancebestand.

De DQV-metingen gebruiken de [kwaliteitscontrole](kwaliteit.md). Een meting
kan nul opleveren, onbekend zijn of niet van toepassing zijn. De toelichting
bij de meting benoemt de vraag, metriek, eenheid en, waar van toepassing,
noemer. In `controle.gpkg` staan de locaties bij de cijfers.

Zie het [veldcontract met vier voorbeelden](../reference/publicatievelden.md).
De voorbeelden zijn ontwikkelfixtures. Voor een echte uitgifte zijn
bevestigde rechten en toepasselijkheidsbesluiten vereist.
