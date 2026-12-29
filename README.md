# Document Parser Agent

Upload a document and an AI agent checks it for problems. It works out the file type, reads the content, runs the
checks for that type, and reports **Pass**, **Fail** or **Incomplete** with what is wrong and where.

Built with Python, Streamlit, NVIDIA's open Nemotron models (through NVIDIA's API) and RapidOCR.

## Setup

You need Python 3.12 and a free API key from [build.nvidia.com](https://build.nvidia.com/settings/api-keys).

```
git clone https://github.com/SyedSameerRizvi/Document-Parser-Agent.git
cd Document-Parser-Agent
python -m venv .venv
.venv\Scripts\activate          (Mac/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

Create a file named `.env` in this folder with your key in it (Git ignores this file):

```
NVIDIA_API_KEY=your-key-here
```

Then start the app:

```
streamlit run app.py
```

Upload files from `samples/` to try it.

## What it checks

| File type | Checks |
|---|---|
| All | Expired dates; missing title, date, or author/issuer; conflicting names, dates or reference numbers; blank, damaged or wrongly named files |
| PDF | Missing sections, wrong section order, missing or wrong logo, missing header or footer, compared with the company template |
| PNG / JPG | No date stamp anywhere in the image, or an expired one |
| DOCX | Unresolved comments, tracked changes, placeholder text |
| XLSX / CSV | Empty required cells, duplicate rows, wrong totals |

## How it works

1. `checks.py` opens the file and finds its real type from its contents, not its name.
2. `agent.py` reads the text in images, scanned pages and pictures with RapidOCR, which runs on your own computer. If
   an image seems to have no date, it looks again at four enlarged parts and then asks a vision model.
3. The AI reads the document and chooses which check tools to call. It then submits the title, issuer, date and any
   conflicting details.
4. Python runs any check the AI skipped, so none are missed.
5. Python confirms that each value the AI reports really is in the document, and points out similar reference numbers
   the AI may have overlooked. The AI then double-checks each conflict.

Exact work (dates, totals, duplicates, tracked changes) is done by Python. The model does the work that needs judgement.

**Results:** any confirmed issue is a Fail. Anything uncertain is listed under "Needs review" and does not fail the
document. If the AI could not finish, the result is Incomplete, never Pass.

## Which models it uses

Twelve hosted models were tried. Eight timed out or were not available. The other four were tested on 14 made-up
documents with known answers: 7 with a conflict, 7 without one or with a missing detail.

| Model | Reading documents | Confirming conflicts | Average time |
|---|---|---|---|
| **Nemotron 3 Ultra 550B, with reasoning** | **13 / 14** | **14 / 14** | **1.7 s** |
| Nemotron 3.5 Super VL 120B, with reasoning | 13 / 14 | 14 / 14 | 5.5 to 7.8 s |
| Nemotron 3 Nano Omni 30B, no reasoning | 6 / 14 | not tested | 2.8 s |
| Nemotron 3.5 Lightning 30B, no reasoning | 6 / 14 | not tested | 2.3 s |

| Job | Model | Backup |
|---|---|---|
| Choosing checks, reading documents, confirming conflicts | Nemotron 3 Ultra | Nemotron 3.5 Super VL |
| Reading text in images | RapidOCR, on your computer | Nemotron 3.5 Super VL, then Nemotron 3 Nano Omni |

## Rules it follows

- Numeric dates are read day first: `03/04/2027` is 3 April 2027. Dates that could be read two ways are noted.
- An old date only fails a document when it is labelled as an expiry or validity date.
- Every spreadsheet column is required unless its header contains "(optional)".
- The title and author can come from the file's properties. The date can't, because every file has a "created" date.
- To add a PDF template, add it to the list in `template.json`, with its logo as an image file. Each PDF is compared with
  the template whose title it contains.
- Blank rows separate the tables on a spreadsheet sheet.

## Tests

```
python -m pytest tests/test_checks.py     (fast, no API key needed)
python -m pytest tests/test_live.py       (runs the real agent on every sample)
```

`python make_samples.py` rebuilds the sample files. All of them are made up.

## Limitations

- The AI can still miss a conflict or misread an unusual document. Check important documents by eye.
- The text of each document is sent to NVIDIA's API, so do not use confidential documents.
- NVIDIA's image models were not working when this was built (December 2026), so the vision model backup for images has
  only been tested with simulated replies.
- The free NVIDIA API allows a limited number of requests per minute. The app waits and tries again when it is reached.
- Only the first 50 scanned pages of a PDF are read. If there are more, the result is Incomplete.
