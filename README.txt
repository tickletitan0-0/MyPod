MyPod - build and install
=========================

1. Put these next to quiet_player.py (copy them from your project folder):
     music.ico        the app icon
     ChicagoFLF.ttf   the Chicago font
   (build.bat still works without them, with a warning.)

2. Double-click build.bat.
   It makes a private Python environment, installs the requirements, builds
   dist\MyPod\MyPod.exe, then builds installer_output\MyPod-Setup-1.0.0.exe
   if Inno Setup 6.3+ is installed (https://jrsoftware.org/isinfo.php).

3. Run the installer. It installs per user, so no admin rights are needed.

Song downloads (Home > Download Song..., or Ctrl+D)
  YouTube needs a JavaScript runtime on the PC: install Deno (deno.com) or
  Node.js 20+, then restart MyPod. Songs are saved to Music\MyPod (change it in
  Settings > Download Folder). When downloads stop working, run build.bat again:
  it pulls the newest yt-dlp, and YouTube changes often.

Version number: edit MyAppVersion in MyPod.iss.
Your library and stats live in %USERPROFILE%\.quiet_player.json and survive updates.
