# assets/demo.tape: the hero demo GIF for the README.
#
# Render with VHS (https://github.com/charmbracelet/vhs):
#   brew install vhs        # or: go install github.com/charmbracelet/vhs@latest
#   vhs assets/demo.tape    # writes assets/demo.gif
#
# Then add it under the hero tagline in README.md:
#   ![etch demo: the full capture -> mine -> compile -> validate -> run loop](assets/demo.gif)

Output assets/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1100
Set Height 760
Set Padding 20
Set Theme "Dracula"
Set TypingSpeed 60ms
Set PlaybackSpeed 1.0

# Clean, recognizable prompt so the GIF reads as a real terminal.
Hide
Type "PS1='$ '" Enter
Type "clear" Enter
Show

Type "uv run etch demo"
Sleep 600ms
Enter

# etch demo runs the whole offline loop in well under a second; hold on the
# savings table so a viewer can read cost / latency / LLM calls eliminated.
Sleep 5s
