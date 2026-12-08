# DM automático por palabra clave

GitHub Actions corre `dm_palabra_clave.py` y responde por privado a quien comenta una palabra activa de `dm-palabras.csv`.

- El original vive en el repo privado `soulmotion-viraler` (`_scripts/dm_palabra_clave.py`). Si cambias algo aquí, cópialo allí.
- `dm-enviados.csv` solo guarda huellas (sha256 con sal): ni usuarios ni ids de Instagram. Los logs tampoco los muestran.
- Secreto necesario: `META_SYSTEM_TOKEN`. La cuenta de Instagram va en `ig-id.txt`.
- El workflow es `.github/workflows/dm-palabra-clave.yml`.
- Palabra nueva para un carrusel: una línea en `dm-palabras.csv`. Un texto cuya primera línea diga BORRADOR no se envía.
