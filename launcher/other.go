//go:build !windows

package main

import "fmt"

func startHidden(dir, name string, args ...string) error {
	fmt.Println("start", name, args)
	return nil
}
func message(title, text string) { fmt.Println(title+":", text) }

func askYesNo(title, text string) bool { fmt.Println(title+":", text); return false }
func installPython() error             { return fmt.Errorf("only on Windows") }
