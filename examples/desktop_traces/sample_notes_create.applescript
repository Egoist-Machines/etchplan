tell application "Notes" to activate
tell application "System Events" to tell process "Notes"
    click menu bar item "File" of menu bar 1
    click menu item "New Note" of menu 1 of menu bar item "File" of menu bar 1
end tell
tell application "System Events" to keystroke "Groceries"
tell application "System Events" to keystroke "
"
tell application "System Events" to keystroke "milk, eggs, bread"
