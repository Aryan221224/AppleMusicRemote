APPLE MUSIC REMOTE
Control Apple Music on your Windows PC from your phone or tablet, without anything coming to the front while you game.

FOLDER
  Apple Music Remote.exe   Double-click to open the control panel (see below). Its icon is the see-through glass music note.
                           Make a desktop shortcut to it if you like (if a shortcut still shows the old picture, delete it
                           and make a new one: Windows remembers old icons).
  app\                     The program (apple_music_remote.py = the phone remote, panel.py = the control panel,
                           assets\ = the icon pictures: phone home screen + control panel window).
  extension\               The Brave helper for browser mode. Load it once (see FIRST-TIME SETUP).
  data\                    Created on first run: config.json (settings), playlists.json, albums.json, history.json, remote.log.
  README.txt               This file.
Needs Python 3 on the PC (python.org, tick "Add to PATH") and phone and PC on the same Wi-Fi. Nothing else.

FIRST-TIME SETUP (the panel guides you: its "Setup check" card lists what is ready and has a button for what is not)
  1. Double-click "Apple Music Remote.exe". The control panel opens and starts the remote.
     Windows Firewall asks about Python: tick "Private networks" and click Allow.
  2. The panel shows the phone address (like 192.168.1.23:8765) and the PIN.
  3. On the phone or tablet open that address in Chrome and type the PIN. Menu > "Add to Home screen" gives a one-tap icon
     with the Apple Music Remote picture (full-size glass tile). An icon you added earlier keeps its old picture:
     remove it from the home screen and add it again.
  4. Browser mode (recommended, nothing ever comes to the front): in Brave open brave://extensions, turn on Developer
     mode, click "Load unpacked" and choose the "extension" folder. Then in the control panel press "Open Apple Music"
     and sign in with your Apple ID once. If a tap on the phone does nothing, allow autoplay for the page:
     brave://settings/content/autoplay > Allowed to autoplay > Add  https://music.apple.com
  5. Updating the extension later: reload it at brave://extensions.

THE CONTROL PANEL (on the PC)
  It runs quietly in the background and shows its own window (Edge, Chrome or Brave, no tabs). Closing the window does not
  stop anything. Double-click the .exe again to bring the window back.
  Remote          Start, Stop, Restart. The phone address (Copy) and the PIN (Show, New PIN).
  Apple Music     Pick the player (Browser 256 kbps in Brave, or PC app Lossless), Open or Close it, and see whether the
                  browser window and the PC app are open. These act on the running remote.
  Startup         Open at Windows startup: starts the control panel and the remote quietly when you sign in.
                  Start the remote with the control panel: so the phone works right after sign-in.
                  Open Apple Music when the remote starts.  Keep my game in front.  Play the next queued song automatically.
  Settings        Player when the remote starts, open songs in (app or browser), country, port, PIN.
                  Most changes are saved at once; the panel then offers "Restart now" because the remote reads them when it starts.
  Tools           Install song info (shows the current song and sends the buttons to Apple Music only).
                  Fix autoplay in the PC app (see below). Folder buttons. The remote log.
  Close all       Stops the remote, closes Apple Music, and ends any leftover copy. "Quit everything" also closes the panel.
  The panel only listens on this PC and every action needs a random token, so web pages cannot control it.

THE PHONE PAGE (five tabs, laid out like the Apple Music app)
  Home       Recently Played, Made for You (more songs from the artists you play), Albums for You (their albums), Top Albums,
             From Your Library, and Browse by Genre (Apple's country charts: top songs and top albums for each genre).
  Search     Songs | Albums switch under the search box. Songs: type a song or artist or paste an Apple Music link;
             "Recently Searched" lists songs you picked. Albums: type an album or artist name; "+" adds an album to
             your library, tap it to open it. "..." on a song gives Like, Play now, Play next, Add to queue, Add to
             playlist, Go to Album, Go to Artist.
  Library    Playlists | Albums switch. Playlists: Liked Songs and your own (+ makes one; Play, Shuffle, rename, delete,
             reorder, remove). Albums: every album you added, newest first.
  Up Next    The queue. Queued songs play before the playlist continues.
  PC         Browser or PC app, Open / Close, and open/closed status for both.
  The bar above the tabs shows what is playing; tap it for Now Playing (artwork, like, previous / play / next,
  a live volume bar showing the PC's real volume and Muted, updated every second or so, plus volume buttons,
  Shuffle / Repeat / Up Next). The corner-arrows button at the top right turns full screen on or off.
  On a tablet (such as the Galaxy Tab S9) the tabs move to a sidebar, lists use two columns in landscape and Now Playing
  puts the artwork beside the controls. If Chrome shows a tiny desktop-style page, turn off "Desktop site" in its menu.

ALBUMS AND ARTISTS (like the Apple Music app)
  - An album opens with its cover, artist, genre and year, Play, Shuffle, Add to Library / In Library and a "..." menu
    (Play next, Add to queue, Remove from Library, Go to Artist). Songs are listed in track order with their length
    (and Disc 1 / Disc 2 headings); the song playing now is highlighted. Tap a song to play the album from it; the next
    songs follow by themselves, and Shuffle / Repeat work the same as for playlists. The foot shows the song count,
    total time, release date and copyright.
  - The artist's name on an album opens the artist page: top songs and all their albums, newest first.
  - Now Playing has a "..." button: Go to Album, Go to Artist, Add to playlist, Add to queue. Back goes back one page at a
    time; tapping a tab leaves the page.
  - "Add to Library" keeps the album (and its song list) in data\albums.json on this PC, so it still opens without
    internet. It does not change your Apple Music library (Apple offers no way to do that from outside the app).
  - Albums, charts and artists come from Apple's public iTunes search and charts, in the country set in Settings,
    so they need the PC to be online (albums in your library open without it).

PLAYLISTS, LIKES, QUEUE
  - Playlists, Liked Songs, albums and history are kept on this PC in the data folder (Liked Songs does not change your Apple
    Music library; Apple offers no way to do that from outside the app). Delete a file to start that part over.
  - Play = in order, Shuffle = random. Shuffle and Repeat (off / all / one) can change while it plays. Songs end and the
    next one starts by itself (browser mode, or the song info package in the PC app).
  - The queue lives in the remote and is emptied when the remote stops. Next plays the first queued song, if any.

BROWSER MODE OR LOSSLESS
  Browser mode plays in the Apple Music web player in Brave at 256 kbps AAC and never shows a window. For Lossless /
  Hi-Res Lossless choose "PC app" (turn Lossless on in the Apple Music app: Settings > Playback). In PC app mode Apple
  Music shows for about 2 seconds at each song start, then your game gets the screen back.
  If the browser window or extension is not available the remote falls back to the PC app automatically.

SONGS OPEN BUT DON'T START IN THE PC APP
  Apple Music for Windows opens a song's page and often does not start it. In the control panel, Tools > "Fix autoplay
  in the PC app": it installs a small helper, then a console window plays a test song and tries up to 8 ways of starting
  it. After each it asks "Is the song playing now?" (y or n). The one that works is saved (after_open / uia_method).
  Keys are only ever sent while the front window's title contains "apple music", so your game never gets stray presses.

SETTINGS FILE (data\config.json, normally edited through the panel)
  pin, port, country, open ("music" or "https"), browser_mode, auto_advance, restore_focus, open_on_start,
  start_remote_with_panel, match, window_title, after_open, after_open_delay, uia_method.

IF SOMETHING IS WRONG
  - The phone can't connect: same Wi-Fi (not guest or mobile data)? Firewall allowed for Python? The PC's address can
    change; the panel always shows the current one.
  - "Port already in use": Start or Restart in the panel replaces an older copy of the remote by itself. Another program
    on that port needs a different port in Settings.
  - Anything odd: Tools > Remote log shows what the remote has been doing; Close all, then Start, resets everything.

SAFETY
  Only devices on your Wi-Fi can reach the remote and they need the PIN (8 wrong tries = 1 minute lock). Never expose the
  port to the internet. Only real music.apple.com / itunes.apple.com links are ever opened.


SETUP CHECK AND UPDATES (control panel)
  Setup check   Opens first. It checks Python, Brave, the network and Windows Firewall, the Brave helper extension and
                the phone connection, and has a button to fix each one (it can install Brave, the song-info package
                and the firewall rule, and set up the helper extension automatically in its own Brave profile).
                A QR code opens the remote on the phone. On the phone, PC tab > Setup check shows what the phone needs.
  Updates       The panel looks on GitHub for a newer version twice a day. "Update" downloads it, checks it, keeps a
                backup in data\update-backup and restarts. Your settings, playlists and PIN are kept.
                "Install updates automatically" does this by itself (off by default). "Open repository" opens the project page.
  If Python is missing, Apple Music Remote.exe offers to install it (Windows 10/11 with winget).
