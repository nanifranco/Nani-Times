# El Diario de Nani

Un periódico personal con **una sola edición al día**. Se arma solo a las 6:00 (hora de Seúl), trae pocas notas por sección y termina con «Fin de la edición». No tiene scroll infinito ni se actualiza durante el día.

## Qué trae

| Sección | Qué entra |
|---|---|
| Robótica y automatización | Robots, PLC, manufactura, industria 4.0, semiconductores |
| Cine y diseño de arte | Cine, festivales, guion, dirección de arte, museos, teatro |
| Corea | Noticias de Corea del Sur |
| México | Lo principal del país |
| Mundo | Lo principal del mundo (cultura general) |
| Ciencia | Descubrimientos, espacio, investigación |

- **Si una sección no trae nada que valga la pena**, en su lugar aparece un *tramo de historia* corto del mismo tema (`historia.json`).
- Arriba sale **«Un día como hoy»**, tomado de Wikipedia en español.
- Se descartan deportes, farándula, reality shows y transmisiones «en vivo / minuto a minuto».

## Activarlo (una sola vez)

1. En GitHub ve a **Settings → Pages** y en *Source* elige **GitHub Actions**.
2. Ve a **Actions → Edición diaria → Run workflow** para sacar la primera edición.
3. Tu periódico queda en `https://nanifranco.github.io/trabajar-/`. Guárdalo en la pantalla de inicio del iPhone (Safari → Compartir → *Agregar a inicio*).

> GitHub Pages en repos **privados** necesita GitHub Pro (gratis con el Student Developer Pack). Si no lo tienes, haz el repo público: no contiene nada personal.

## Ajustarlo

Todo se cambia en `feeds.json`, sin tocar código:

- `intereses`: palabras que suben una nota al principio de su sección.
- `evitar`: palabras que descartan una nota.
- `palabras` (en cada sección): la nota tiene que traer al menos una para entrar; si ninguna la trae, sale historia.
- `notas_por_seccion`, `hora_edicion`, `zona_horaria`, y las `fuentes` (cualquier RSS).

Para agregar tramos de historia, añade entradas a `historia.json` con `tema` igual al de una sección (`robotica`, `cine`, `corea`, `mexico`, `general`, `ciencia`).

## Probarlo en tu compu

```bash
python3 build.py            # descarga las noticias y crea _site/index.html
open _site/index.html
```

Solo usa Python 3.9+ sin librerías extra.
