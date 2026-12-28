# ascii-launch

A spinning 3D ASCII splash screen for terminal apps that hides startup time, shatters into particles, and morphs seamlessly into the program's real first screen.

Built with pure Python 3 standard library (zero external dependencies). While the 3D shape spins, your program starts inside a hidden PTY; once its first screen settles, its characters become particle targets and the terminal hands over seamlessly to the live interactive session.

Colors automatically match your active [Omarchy](https://omarchy.org/) theme via `omarchy-theme-color --all` (with a built-in fallback palette on non-Omarchy systems).

## Shapes

- `donut` — spinning 3D torus
- `globe` — shaded sphere with bright meridians and parallels
- `cube` — rotating 3D cube with highlighted edges
- `knot` — 3D trefoil knot tube
- `helix` — rotating double helix
- `mobius` — two-sided Möbius strip
- `gyro` — triple nested gimbal rings with a glowing core
- `ripples` — expanding 2D wave rings across the terminal

## Install

```bash
git clone https://github.com/JoeHarding/ascii-launch.git
cd ascii-launch
./install.sh
```

Make sure `~/.local/bin` is on your `PATH`.

### Auto-wrap terminal apps

Add a short loop to `~/.bashrc` (or `~/.zshrc`) for any CLI/TUI apps you want animated on launch:

```bash
# ASCII launch animation for terminal apps (ASCII_LAUNCH=0 to skip)
for _app in claude hermes agy fastfetch btop; do
  eval "$_app() { ascii-launch $_app \"\$@\"; }"
done
unset _app
```

When stdout/stdin is not a TTY (pipes, scripts, subshells), or when `ASCII_LAUNCH=0` is set, `ascii-launch` transparently `exec`s the command with zero overhead.

## Usage

```bash
# Launch a command with a random shape
ascii-launch claude
ascii-launch agy

# Pick a specific shape
ascii-launch -s knot btop
ascii-launch -s helix -- fastfetch

# Override the typed title under the shape
ascii-launch -t "Claude Code" claude

# Skip the animation for a single invocation
ASCII_LAUNCH=0 claude

# Restrict random selection to favourite shapes
export ASCII_LAUNCH_SHAPES="donut,knot,gyro,helix"

# Preview all shapes cycling into fastfetch (or another command)
ascii-launch --demo
ascii-launch --demo -s gyro -- ls -la

# Dump frames as text files without drawing
ascii-launch --dump ./dump -s donut --size 100x40
```

## Credits

The scrambled intro, color ramp, typed status line, flight pairing, and morph timing follow [omalauncher](https://github.com/SimonSchubert/omalauncher)'s `LaunchSplash.kt` / `AsciiArt.kt` (MIT, © 2026 Simon Schubert and contributors). The extra 3D shapes, PTY launcher, and terminal emulator are original.

## License

MIT
