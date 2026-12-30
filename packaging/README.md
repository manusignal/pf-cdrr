# Install on another Mac

Users run the command in the [main README](../README.md). This page is about building the package. `packaging/release.sh 0.1.0` builds it together with the matching source, checksums and installer.

`packaging/build_macos.py` assembles one folder of about 280 MB with the app, a private Python and the routing engine. It uses the KiCad 9 or 10 already on the computer for reading, writing and checking boards.

```sh
PCBWORLD_ROOT=/path/to/PCBWorld /path/to/environment/bin/python packaging/build_macos.py
./dist/ManuRouter/install-plugin     # adds the button to KiCad 9 and 10
```

Restart the PCB editor. **ManuRouter** appears under Tools, External Plugins. `./dist/ManuRouter/manurouter` starts ManuRouter without KiCad. The folder can live anywhere, but run `install-plugin` again after moving it.

## No language model needed

The package starts without one, and the video below was recorded that way. To describe changes in words, start `manurouter` with `--llm-url` for a local server such as Ollama or LM Studio, or for a hosted service with an OpenAI-compatible address. Net and component names go to that address. The model itself is not part of the package.

## Using the button

[An earlier 91-second video](../visuals/manurouter_kicad_button.mp4) shows the browser review from KiCad. A script pressed the real controls. The 30-second search plays at eight times speed and says so. Everything else is in real time.

1. Save the board and press the button. A window opens in the PCB editor. The first start can take a minute. Nets of selected tracks and parts, and nets that are broken, are already checked.
2. Describe what you want and choose **Read request**, or check the nets, layers and parts to avoid by hand.
3. Choose **Find routes**. Each route that passes KiCad's checks is listed with a preview.
4. Choose **Apply to board**. Refill the zones with B, run the design rules check and save. For another change, press the button again after saving.

**Open in browser** shows the full review. A repair approved there is offered the next time you press the button.

[A 74-second video](../visuals/manurouter_in_kicad.mp4) shows this in KiCad 10.0.9.

**Language model...** sets the model for written requests: none, one on this computer, or a service with your own key. **Look on this computer** finds Ollama, LM Studio and llama.cpp at their usual addresses. **Save and test** sends a small sample request. Models outside your own network need https. The key is stored in the workspace in a file only you can read.

The button refuses when tracks, vias or parts differ from the saved file, when a track to be removed is missing or locked, and when ManuRouter has not checked this exact file. It never saves the board.

## How KiCad 10 works with an engine built from KiCad 9

The engine cannot open KiCad 10 files. It gets a private copy in the KiCad 9 format that keeps layers, setup, nets, pads, copper, outlines and rule areas. The routed tracks go back onto the original board, and the installed KiCad 10 judges that board with the project's own rules. A fault in the conversion can cost a repair. It cannot pass one.

Writing a repair with KiCad 10 to a project last saved in KiCad 9 upgrades the board file, as saving in KiCad 10 does.

## What was tested

- All tests pass against the official KiCad 9.0.8 and 10.0.9 applications. The last changes, to loose ends and outline comparison, were rerun on 10.0.9 and on the development build.
- The packaged folder ran from another location with the development folders blocked from reading. It opened, repaired, approved and wrote the demo project on both versions.
- The button was pressed through the menu of the real KiCad 10.0.9 PCB editor by a script, before and after an approval. The repair appeared on the open board. In KiCad 9 the same code was run through KiCad's Python, not the editor window.

## Known limits

- **macOS version.** Six of our own libraries were compiled for macOS 26 and will not load on earlier versions. They need a rebuild with an older deployment target. The package is for Apple silicon only.
- **Signing.** macOS blocks unsigned software that arrives through a browser. `packaging/install.sh` fetches the package with curl instead, which works without an Apple Developer account. It was tested from a local server on the build machine. An account is only needed for a download that opens with a double click.
- **Licence.** The project is under GPL version 3 or later, like the KiCad code in its engine. A release must offer the matching source, including the engine's. See [the notice](../NOTICE.md).
- **No second computer.** Nobody has installed it on another Mac. Windows and Linux are not covered.
