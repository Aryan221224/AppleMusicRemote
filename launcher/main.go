package main

import (
	"os"
	"path/filepath"
	"sort"
)

// pythonCommands lists, in order, the ways to start Python without a console window.
func pythonCommands(script string, args []string) [][]string {
	tail := append([]string{}, args...)
	return [][]string{
		append([]string{"pyw", "-3", script}, tail...),
		append([]string{"pythonw", script}, tail...),
		append([]string{"py", "-3", script}, tail...),
		append([]string{"python", script}, tail...),
	}
}

// pythonGlobs lists where a freshly installed Python lives when it is not on PATH yet (a new install only reaches
// PATH for programs started afterwards).
func pythonGlobs(env func(string) string) []string {
	var out []string
	if d := env("LOCALAPPDATA"); d != "" {
		out = append(out, filepath.Join(d, "Programs", "Python", "Python3*", "pythonw.exe"))
	}
	for _, k := range []string{"ProgramFiles", "ProgramFiles(x86)"} {
		if d := env(k); d != "" {
			out = append(out, filepath.Join(d, "Python3*", "pythonw.exe"))
		}
	}
	return out
}

// findPythonw returns the newest pythonw.exe found in the usual install folders, or "".
func findPythonw(env func(string) string) string {
	var found []string
	for _, g := range pythonGlobs(env) {
		m, _ := filepath.Glob(g)
		found = append(found, m...)
	}
	if len(found) == 0 {
		return ""
	}
	sort.Strings(found)
	return found[len(found)-1]
}

// panelScript is where the control panel lives, next to this program: app\panel.py
func panelScript(dir string) string {
	return filepath.Join(dir, "app", "panel.py")
}

// main starts the control panel (it shows its own window, starts the remote and handles everything else).
// "--background" is passed through: it starts everything without showing the window (used at Windows startup).
func main() {
	exe, err := os.Executable()
	if err != nil {
		message("Apple Music Remote", "Could not find where this program is: "+err.Error())
		return
	}
	dir := filepath.Dir(exe)
	script := panelScript(dir)
	if _, err := os.Stat(script); err != nil {
		message("Apple Music Remote", "app\\panel.py was not found next to this program.\nKeep this .exe inside the AppleMusicRemote folder (make a shortcut to put it on the desktop).")
		return
	}
	for _, cmd := range pythonCommands(script, os.Args[1:]) {
		if err := startHidden(dir, cmd[0], cmd[1:]...); err == nil {
			return
		}
	}
	// Python is missing: offer to install it, then start again.
	if !askYesNo("Apple Music Remote", "Python is needed to run Apple Music Remote and was not found on this PC.\n\nInstall it now? (about 1 minute, needs internet)") {
		message("Apple Music Remote", "Without Python the control panel cannot start.\nInstall Python from python.org (tick \"Add to PATH\") and open this program again.")
		return
	}
	if err := installPython(); err != nil {
		message("Apple Music Remote", "Python could not be installed automatically ("+err.Error()+").\nInstall it from python.org (tick \"Add to PATH\") and open this program again.")
		return
	}
	if py := findPythonw(os.Getenv); py != "" {
		if err := startHidden(dir, py, append([]string{script}, os.Args[1:]...)...); err == nil {
			return
		}
	}
	for _, cmd := range pythonCommands(script, os.Args[1:]) {
		if err := startHidden(dir, cmd[0], cmd[1:]...); err == nil {
			return
		}
	}
	message("Apple Music Remote", "Python is installed now. Please open Apple Music Remote once more.")
}
