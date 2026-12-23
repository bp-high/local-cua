localcua @VERSION@
A computer-use agent that runs entirely on your Mac.
https://github.com/bp-high/local-cua

INSTALL
  Double-click "Install localcua". It opens Terminal and:
    - installs llama.cpp (the model runtime) with Homebrew, if it is missing;
    - installs localcua into its own Python environment in ~/.local/share/localcua;
    - adds a "localcua" app to ~/Applications and a "localcua" command to ~/.local/bin.
  Homebrew (https://brew.sh) and an internet connection are needed.

  If macOS says the installer can't be opened because it is from an unidentified
  developer: right-click "Install localcua", choose Open, then click Open.

FIRST STEPS
  1. Open the localcua app (in ~/Applications, or search for it with Spotlight).
  2. Model tab: download the build marked "Best fit".
  3. Permissions tab: grant Screen Recording and Accessibility, then reopen the app.
  4. Chat tab: ask for a task, for example
     "Open Notes and make a note called Groceries with eggs, milk and bread."

  To stop the agent at any time, press Esc twice.

REQUIREMENTS
  A Mac with Apple silicon and macOS 13 or newer. 24 GB of memory or more is recommended.

UPDATE OR REMOVE
  Update: install a newer release the same way.
  Remove: in Terminal, run
    curl -fsSL https://github.com/bp-high/local-cua/releases/latest/download/install.sh | bash -s -- --uninstall
  Your settings, memory and models stay in ~/.localcua until you delete that folder.
