# Install a browser

Read this only when the Linux launcher reports that Chrome or Edge is not installed. The launcher installs nothing.

Ask the user which one they prefer, then install the vendor's package, which also registers an apt/dnf repository for updates (Chromium is not supported):

- Chrome: download `google-chrome-stable_current_amd64.deb` (or `_x86_64.rpm`) from `https://dl.google.com/linux/direct/`, then `sudo apt install ./<file>.deb` or `sudo dnf install ./<file>.rpm`.
- Edge: set up Microsoft's repository per `https://learn.microsoft.com/microsoft-edge/`, then install `microsoft-edge-stable`.

Then run the launcher again.
