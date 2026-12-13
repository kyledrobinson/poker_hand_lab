# Poker Hand Lab

A poker study and hand-replay application. This repository starts with the application code from the running Poker Hand Lab deployment. Live accounts, hand history, site configuration, credentials, and tunnel settings are not part of this repository.

## Local development

Python 3.13 is used by the deployment image. From this directory:

```powershell
python -m pip install "pokerkit==0.7.7" numpy
python -m poker_lab.web --port 8766
```

Open http://127.0.0.1:8766. Local mode stores its data separately from the live site. Photo-reading features require an Anthropic API key configured as a local environment variable; never commit the key or other credentials.

## Repository baseline

The initial commit records the application files running on the live site at the time of import. The separate local working source may contain newer changes and has not been merged into this baseline. This repository does not automatically deploy to the live server.

