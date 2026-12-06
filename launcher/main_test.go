package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestPythonCommandsOrder(t *testing.T) {
	c := pythonCommands("x.py", []string{"--background"})
	if c[0][0] != "pyw" || c[len(c)-1][0] != "python" {
		t.Fatal(c)
	}
	for _, cmd := range c {
		if cmd[len(cmd)-1] != "--background" {
			t.Fatal("flag not passed:", cmd)
		}
	}
}

func TestPanelScript(t *testing.T) {
	got := panelScript(filepath.Join("a", "b"))
	if got != filepath.Join("a", "b", "app", "panel.py") {
		t.Fatal(got)
	}
}

func TestPythonGlobsAndFind(t *testing.T) {
	dir := t.TempDir()
	for _, v := range []string{"Python311", "Python312"} {
		p := filepath.Join(dir, "Programs", "Python", v)
		if err := os.MkdirAll(p, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(p, "pythonw.exe"), []byte("x"), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	env := func(k string) string {
		if k == "LOCALAPPDATA" {
			return dir
		}
		return ""
	}
	got := findPythonw(env)
	if filepath.Base(filepath.Dir(got)) != "Python312" {
		t.Fatalf("want the newest Python, got %q", got)
	}
	if findPythonw(func(string) string { return "" }) != "" {
		t.Fatal("nothing should be found without any folders")
	}
}
