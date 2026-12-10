# Regenerate docs/assets/cli-demo.gif and docs/assets/example.svg from the
# repository root:
#   vhs docs/assets/cli-demo.tape

Output docs/assets/cli-demo.gif

Set Shell "bash"
Set FontFamily "Menlo"
Set FontSize 16
Set LineHeight 1.25
Set Width 820
Set Height 465
Set Padding 20
Set WindowBar Colorful
Set WindowBarSize 36
Set BorderRadius 10
Set Theme "Catppuccin Mocha"
Set TypingSpeed 45ms
Set Framerate 30

Hide
Type 'export REPO_ROOT="$PWD"'
Enter
Type 'export PATH="$REPO_ROOT/.venv/bin:$PATH"'
Enter
Type 'DEMO_DIR="$(mktemp -d)"'
Enter
Type 'cp "$REPO_ROOT/docs/assets/Example.java" "$DEMO_DIR/Example.java"'
Enter
Type 'cd "$DEMO_DIR"'
Enter
Type 'export PS1="$ "'
Enter
Type "clear"
Enter
Sleep 300ms
Show

Sleep 500ms

Type "cat -n Example.java"
Sleep 300ms
Enter
Sleep 1800ms

Type "pycodevis render Example.java -o example.svg"
Sleep 300ms
Enter
Sleep 2200ms

Type "ls -lh example.svg"
Sleep 300ms
Enter
Sleep 2800ms

Hide
Type 'cp example.svg "$REPO_ROOT/docs/assets/example.svg"'
Enter
Type 'cd "$REPO_ROOT" && rm -rf "$DEMO_DIR"'
Enter
Sleep 300ms
