# KiCad preview plugin

Experimental, held back from distribution pending testing in the KiCad GUI.
The preview accepts an unrouted board and saves an independent candidate in a
temporary folder. It does not apply copper to the open board. Open the printed
path, copy any relevant custom rules, run DRC, and save the candidate elsewhere
if you want to keep it. Use the PNS CLI for ECO work.

For development set PFCDRR_ROOT to the checkout and PFCDRR_PYTHON to the
Python interpreter used for the native build. Load this directory as a
KiCad scripting plugin. The CLI wrapper is covered by the release tests.
