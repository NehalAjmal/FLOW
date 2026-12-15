FLOW beta for Mac - how to use it
=================================

Thank you for testing FLOW!

START
  1. Unzip the download. Drag FLOW.app into your Applications folder.
  2. The first time, macOS will say it can't check FLOW (it isn't from the App
     Store). Open it like this:
       - Double-click FLOW.app and click "Done" (or "OK") on the warning.
       - Open System Settings > Privacy & Security, scroll down, and click
         "Open Anyway" next to FLOW. Confirm with your password.
     If it says FLOW "is damaged", open Terminal and run:
         xattr -dr com.apple.quarantine /Applications/FLOW.app
     then double-click FLOW.app again.
  3. The first start takes up to a minute. Create an account (it stays on this
     Mac) and follow the setup.

PERMISSIONS (macOS asks once)
  - Input Monitoring / Accessibility: lets FLOW count key presses and see which
    kind of app is in front (never what you type). If FLOW says "Behavior sensing
    isn't connected", open System Settings > Privacy & Security > Input Monitoring
    (and Accessibility), turn on FLOW, then quit FLOW and open it again.
  - Camera: only if you turn the camera on in FLOW. Click "Allow" when asked,
    then end the session and start a new one.

DAILY USE
  - Start a focus session whenever you sit down to work, and end it when you stop.
  - FLOW nudges you if nothing happens on the computer for about 4 minutes, or a
    video or music app stays in front. Pause the session if you step away.
  - Answer the nudges honestly: take the break, snooze, or tell FLOW it was wrong.
  - To stop FLOW completely, quit it (Cmd+Q, or Quit from the menu bar icon).

WHAT IS SHARED WITH THE STUDY TEAM
  When a session ends (or about 30 minutes after FLOW was quit without ending it),
  FLOW sends one row of numbers, tagged only with your participant code: session
  length, focus score summary, how many nudges you got and how you answered them,
  breaks, and your 1-5 ratings. It never sends what you typed, your task, window
  or app names, camera images, your name or your email.

SOMETHING WENT WRONG?
  Quit FLOW and open it again. If it still fails, send the study team the folder
  ~/Library/Logs/FLOW (in Finder: Go > Go to Folder, paste ~/Library/Logs/FLOW).

AT THE END OF THE STUDY
  Quit FLOW, delete FLOW.app, and delete the folder
  ~/Library/Application Support/FLOW.
