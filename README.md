# Formula-It
Repository for Italian Multiword Lexicon Formula-IT

FormulaIT pipeline

Dependencies

Python 3.10+

Ollama

python -m pip install openpyxl matplotlib upsetplot rdflib requests

Install and start Ollama, then download the models:

ollama pull qwen3:8b
ollama pull mistral:latest
ollama pull llama3.1:8b
ollama pull gemma3:12b
ollama pull qwen2.5:7b
ollama serve

Required files

Scripts

PARSEME extractor input

Download PARSEME from: https://lindat.mff.cuni.cz/repository/items/2cdf777c-6d39-42bd-8455-5d84ac9da267

Other resources extractor input

Sources/
├── *.tsv github.com/ilariamanfredi/mwe-annotation-ita
├── https://vlo.clarin.eu/record/https_58__47__47_hdl.handle.net_47_20.500.11752_47_ILC-1002_64_format_61_cmdi?4&count=2&index=0&q=magic+lemmatized
├── https://vlo.clarin.eu/record/https_58__47__47_hdl.handle.net_47_11372_47_LRT-2894_64_format_61_cmdi?6&count=96&index=1&q=italian+content+words
└── MWE_combinet_release_1.0_submission.xlsx https://amsacta.unibo.it/id/eprint/6506/

Optional merger file

canonical_form_overrides.csv



complit.ttl https://vlo.clarin.eu/record/https_58__47__47_hdl.handle.net_47_20.500.11752_47_ILC-1007_64_format_61_cmdi?8&q=compl&index=0&count=6

Commands

1. Extract PARSEME data

python ExtractorParseme.py path/to/parseme_corpus \
  --output-dir mwe_output

Main output used by the merger:

mwe_output/all_mwes.json

2. Extract MWE_Annotation_ITA, ICW, MGLF and CombiNet data

python ExtractorOther.py \
 



3. Merge the extracted data

Without manual overrides:

python mwe_merger1.py \
  --parseme mwe_output/all_mwes.json \
  --bio mwe_only.json \
  --output-dir merged_output

With manual canonical-form overrides:

python mwe_merger1.py \
  --parseme mwe_output/all_mwes.json \
  --bio mwe_only.json \
  --canonical-overrides canonical_form_overrides.csv \
  --output-dir merged_output

Main outputs used by the converter:

merged_output/lessico.json
merged_output/attestazioni.json

4. Convert to OntoLex-Lemon

Without ComPL-it linking:

python ontolexconverter.py \
  --lexicon merged_output/lessico.json \
  --attestations merged_output/attestazioni.json \
  --output-dir output

With ComPL-it linking:

python ontolexconverter.py \
  --lexicon merged_output/lessico.json \
  --attestations merged_output/attestazioni.json \
  --complit complit.ttl \
  --complit-format turtle \
  --output-dir output

Main output used for definition generation:

output/formulait.ttl

5. Generate and evaluate definitions

Full test sample:

python definitionwithevaluator.py \
  --input-ttl output/formulait.ttl \
  --mode test \
  --selection diverse-random \
  --limit 50 \
  --per-source 25 \
  --selection-seed 42 \
  --models qwen3:8b mistral:latest llama3.1:8b gemma3:12b \
  --num-predict 250 \
  --prepare-evaluation \
  --judge-model qwen2.5:7b \
  --judge-temperature 0 \
  --judge-num-predict 250
