//go:build windows

package main

import (
	"os/exec"
	"syscall"
	"unsafe"
)

const createNoWindow = 0x08000000

func startHidden(dir, name string, args ...string) error {
	c := exec.Command(name, args...)
	c.Dir = dir
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}
	if err := c.Start(); err != nil {
		return err
	}
	return c.Process.Release()
}

// askYesNo shows a Yes/No question and reports whether Yes was chosen.
func askYesNo(title, text string) bool {
	user32 := syscall.NewLazyDLL("user32.dll")
	box := user32.NewProc("MessageBoxW")
	t, _ := syscall.UTF16PtrFromString(title)
	m, _ := syscall.UTF16PtrFromString(text)
	r, _, _ := box.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), 0x24) // MB_YESNO | MB_ICONQUESTION
	return r == 6                                                                        // IDYES
}

// installPython installs Python for the current user with winget (a console window shows the progress).
func installPython() error {
	c := exec.Command("winget", "install", "-e", "--id", "Python.Python.3.12", "--scope", "user",
		"--accept-package-agreements", "--accept-source-agreements")
	return c.Run()
}

func message(title, text string) {
	user32 := syscall.NewLazyDLL("user32.dll")
	box := user32.NewProc("MessageBoxW")
	t, _ := syscall.UTF16PtrFromString(title)
	m, _ := syscall.UTF16PtrFromString(text)
	box.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), 0x40)
}
