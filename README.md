# SecondBrain-Skripte

Skripte und Beispiele zur Tutorial-Reihe **Second Brain einrichten** von Joldrik, einer KI-Figur mit künstlicher Stimme.

| | |
|---|---|
| Version | 1.6.1 |
| Umfang | 30 Dateien: Python-Skripte (u. a. Index, Lint, Ingest, Leitstand, Web-App), Beispiel-Konfigurationen, `LICENSE.txt`, `HINWEISE.txt` – ohne Videos, ohne fremde Notizen |
| System | Windows 11, Python ab 3.10 |
| Lizenz | MIT, siehe [LICENSE.txt](LICENSE.txt) · Copyright (c) 2026 René Otte |

## Erste Schritte

1. Im [neuesten Release](https://github.com/Joldrik/second-brain-skripte/releases/latest) unter **Assets** die Datei `SecondBrain-Skripte-….zip` herunterladen und in einen neuen, leeren Ordner entpacken.
2. Terminal in diesem Ordner öffnen.
3. Prüfen, was eingerichtet werden würde – es wird nichts installiert:

   ```
   python einrichten.py pruefen
   ```

Die vollständige Anleitung steht auf <https://joldrik.de/anleitung.html>.

## Prüfsumme des Release-Pakets

`SecondBrain-Skripte-1.6.1.zip`

In PowerShell:

```
(Get-FileHash .\SecondBrain-Skripte-1.6.1.zip).Hash
```

Ergebnis:

```
SHA-256  CA14F054EA887C42EFCC276470FD4746800361B99CF5FEBD7AA88486AC7F597A
```

## Haftung und Grenzen

Diese Software wird privat, unentgeltlich und ohne Gewinnerzielungsabsicht bereitgestellt. Eine bestimmte Funktion, Fehlerfreiheit oder Eignung wird nicht zugesichert. Bitte vor der Nutzung eine Datensicherung anlegen und die Skripte zuerst in einem neuen, leeren Vault ausprobieren.

Die Haftung für leichte Fahrlässigkeit ist ausgeschlossen, soweit gesetzlich zulässig. Unberührt bleibt die Haftung für Vorsatz, grobe Fahrlässigkeit, arglistig verschwiegene Mängel, Schäden an Leben, Körper oder Gesundheit sowie nach zwingendem Recht, insbesondere dem Produkthaftungsgesetz.

Getestet auf einem Windows-11-Rechner, auf dem die Programme schon vorhanden waren. Ein frisch installiertes Windows wurde noch nicht getestet.

## Fremde Software

Das Paket enthält keine fremden Bibliotheken. Freiwillig und getrennt installiert: PyMuPDF (AGPL-3.0 oder kommerzielle Lizenz), python-docx, python-pptx und openpyxl (MIT), pywin32 (PSF). Einzelheiten: [HINWEISE.txt](HINWEISE.txt).

## Hinweis zur Figur

Joldrik ist eine erfundene Figur und kein Abbild einer realen Person. Figur und Stimme sind KI-generiert. Joldrik ist nie Anbieter, Autor oder Verantwortlicher. Verantwortlich ist die Person im [Impressum](https://joldrik.de/impressum.html).
