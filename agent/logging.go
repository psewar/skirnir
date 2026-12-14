package main

import (
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"sync"
	"time"
	"unicode/utf8"

	"gopkg.in/natefinch/lumberjack.v2"
)

// Logger writes to a rotated file and optionally to the console (run mode).
type Logger struct {
	*log.Logger
	debug bool
	file  *lumberjack.Logger

	gmu   sync.Mutex
	gates map[string]*logGate // PeerInfof/PeerWarnf: lines per kind in the current window
	now   func() time.Time    // nil = time.Now; tests set a clock
}

// Lines whose cause the router controls - a request frame, a control message, an update order - are limited per kind
// (agent 0.44.2, ADR-0194, TM-14): at most peerLogBurst lines of a kind per peerLogWindow, so a router that repeats the cause
// at will cannot fill the disk or bury other lines. The next line written for the kind says how many were withheld, as
// the router's own audit lines do (ADR-0057). Text the router supplied goes into such a line as %q of peerText: quoted,
// with line breaks and control characters escaped, so it cannot forge further log lines, and clipped to peerTextMax bytes.
const (
	peerLogBurst  = 10
	peerLogWindow = time.Minute
	peerTextMax   = 200
)

// logGate counts the lines of one kind in the current window.
type logGate struct {
	start    time.Time
	written  int
	withheld int
}

func newLogger(cfg LogCfg, name string, console bool) (*Logger, error) {
	if err := os.MkdirAll(cfg.Dir, 0o755); err != nil {
		return nil, fmt.Errorf("log directory %s: %w", cfg.Dir, err)
	}
	lj := &lumberjack.Logger{
		Filename:   filepath.Join(cfg.Dir, name+".log"),
		MaxSize:    cfg.MaxSizeMB,
		MaxBackups: cfg.MaxBackups,
		LocalTime:  true,
	}
	var w io.Writer = lj
	if console {
		w = io.MultiWriter(os.Stdout, lj)
	}
	return &Logger{Logger: log.New(w, "", 0), debug: cfg.Debug, file: lj}, nil
}

func (l *Logger) line(level, format string, a ...any) {
	l.Logger.Printf("%s %-5s %s", time.Now().Format("2006-01-02 15:04:05"), level, fmt.Sprintf(format, a...))
}

func (l *Logger) Infof(format string, a ...any)  { l.line("INFO", format, a...) }
func (l *Logger) Warnf(format string, a ...any)  { l.line("WARN", format, a...) }
func (l *Logger) Errorf(format string, a ...any) { l.line("ERROR", format, a...) }
func (l *Logger) Debugf(format string, a ...any) {
	if l.debug {
		l.line("DEBUG", format, a...)
	}
}

// PeerInfof and PeerWarnf write a line whose cause the router controls, limited per kind (ADR-0194). kind is a fixed name
// chosen at the call site, never text from the router, so the table of kinds stays as small as the code.
func (l *Logger) PeerInfof(kind, format string, a ...any) { l.peerLine(kind, "INFO", format, a...) }
func (l *Logger) PeerWarnf(kind, format string, a ...any) { l.peerLine(kind, "WARN", format, a...) }

func (l *Logger) peerLine(kind, level, format string, a ...any) {
	ok, withheld := l.admit(kind)
	if !ok {
		return
	}
	msg := fmt.Sprintf(format, a...)
	if withheld > 0 {
		msg += fmt.Sprintf(" (%d similar lines withheld)", withheld)
	}
	l.line(level, "%s", msg)
}

// admit counts a line of kind: ok when the kind has written fewer than peerLogBurst lines in the current window, with the
// number withheld since its last written line.
func (l *Logger) admit(kind string) (ok bool, withheld int) {
	l.gmu.Lock()
	defer l.gmu.Unlock()
	now := time.Now()
	if l.now != nil {
		now = l.now()
	}
	if l.gates == nil {
		l.gates = map[string]*logGate{}
	}
	g := l.gates[kind]
	if g == nil {
		g = &logGate{start: now}
		l.gates[kind] = g
	}
	if now.Sub(g.start) >= peerLogWindow {
		g.start, g.written = now, 0
	}
	if g.written >= peerLogBurst {
		g.withheld++
		return false, 0
	}
	g.written++
	withheld, g.withheld = g.withheld, 0
	return true, withheld
}

// peerText clips text the router supplied to peerTextMax bytes, on a character boundary, for a %q in a log line: a REQ
// frame may carry a path of many megabytes.
func peerText(s string) string {
	if len(s) <= peerTextMax {
		return s
	}
	cut := peerTextMax
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut] + "..."
}

// childWriter is the target for a child process's stdout/stderr: its own rotated file,
// each line timestamped to locate crash times.
type childWriter struct {
	lj     *lumberjack.Logger
	buf    []byte
	onLine func(line string) // optional: each complete line (without timestamp), e.g. for the truncation watcher
}

func newChildWriter(cfg LogCfg, name string) *childWriter {
	return &childWriter{lj: &lumberjack.Logger{
		Filename: filepath.Join(cfg.Dir, name+".log"), MaxSize: cfg.MaxSizeMB, MaxBackups: cfg.MaxBackups, LocalTime: true}}
}

func (w *childWriter) Write(p []byte) (int, error) {
	w.buf = append(w.buf, p...)
	for {
		i := indexByte(w.buf, '\n')
		if i < 0 {
			break
		}
		line := w.buf[:i]
		if len(line) > 0 && line[len(line)-1] == '\r' {
			line = line[:len(line)-1]
		}
		fmt.Fprintf(w.lj, "%s %s\n", time.Now().Format("2006-01-02 15:04:05"), line)
		if w.onLine != nil {
			w.onLine(string(line))
		}
		w.buf = w.buf[i+1:]
	}
	if len(w.buf) > 64*1024 { // do not accumulate an endless line in memory
		fmt.Fprintf(w.lj, "%s %s\n", time.Now().Format("2006-01-02 15:04:05"), w.buf)
		w.buf = w.buf[:0]
	}
	return len(p), nil
}

func indexByte(b []byte, c byte) int {
	for i, x := range b {
		if x == c {
			return i
		}
	}
	return -1
}
