# -*- coding: utf-8 -*-
from burp import IBurpExtender, ITab
from javax.swing import (
    JPanel, JTextArea, JScrollPane, JButton, JPopupMenu, JMenuItem,
    SwingUtilities, KeyStroke, AbstractAction, JComponent, JOptionPane
)
from javax.swing.text import AbstractDocument, DocumentFilter, NavigationFilter
from java.awt import BorderLayout, Color, Font, Dimension
from java.awt.event import KeyAdapter, KeyEvent, ActionListener
from java.lang import Runnable, Thread, System, ProcessBuilder
from java.io import BufferedReader, InputStreamReader, OutputStreamWriter, PrintWriter, File

# ======================================================================
# Module-level helper classes
# ======================================================================

class TerminalDocumentFilter(DocumentFilter):
    def __init__(self, extender):
        self.ext = extender
    def insertString(self, fb, offset, string, attr):
        if offset >= self.ext.prompt_start:
            fb.insertString(offset, string, attr)
    def remove(self, fb, offset, length):
        if offset >= self.ext.prompt_start:
            fb.remove(offset, length)
    def replace(self, fb, offset, length, string, attr):
        if offset >= self.ext.prompt_start:
            fb.replace(offset, length, string, attr)

class TerminalNavigationFilter(NavigationFilter):
    def __init__(self, extender):
        self.ext = extender
    def setDot(self, fb, dot, bias):
        if dot < self.ext.prompt_start:
            dot = self.ext.prompt_start
        fb.setDot(dot, bias)
    def moveDot(self, fb, dot, bias):
        if dot < self.ext.prompt_start:
            dot = self.ext.prompt_start
        fb.moveDot(dot, bias)

class TerminalKeyListener(KeyAdapter):
    def __init__(self, extender):
        self.ext = extender
    def keyPressed(self, e):
        if e.getKeyCode() == KeyEvent.VK_ENTER:
            e.consume()
            self.ext.execute_current_line()

class FontSizeAction(AbstractAction):
    def __init__(self, action_fn):
        self.action_fn = action_fn
    def actionPerformed(self, e):
        self.action_fn()

# ======================================================================
# Main Burp Extension
# ======================================================================

class BurpExtender(IBurpExtender, ITab):
    def registerExtenderCallbacks(self, callbacks):
        self._callbacks = callbacks
        try:
            callbacks.setExtensionName("Burp Terminal")
        except Exception as e:
            callbacks.printError("setExtensionName: " + str(e))
            return

        # -------- state ----------
        self.shell_process = None
        self.stdin_writer = None
        self.current_dir = System.getProperty("user.home")
        self.shell_ready = False
        self.command_running = False
        self.sentinel = "__BURP_SENTINEL__"
        self.font_size = 13
        self.prompt_start = 0
        self.snippets = self._load_snippets()
        self.search_term = ""
        self.last_search_pos = 0

        # -------- build UI ----------
        try:
            self.panel = JPanel(BorderLayout())

            # ---- toolbar ----
            toolbar = JPanel()
            toolbar.setLayout(BorderLayout())
            toolbar.setBackground(Color.DARK_GRAY)

            # Start Shell button
            self.start_btn = JButton("Start Shell", actionPerformed=self.start_shell)
            toolbar.add(self.start_btn, BorderLayout.WEST)

            # Snippets button (with popup menu)
            self.snippets_btn = JButton("Snippets")
            self.snippets_popup = JPopupMenu()
            self.snippets_btn.addActionListener(self._show_snippets_popup)
            self._rebuild_snippets_popup()
            toolbar.add(self.snippets_btn, BorderLayout.CENTER)

            # Find button
            find_btn = JButton("Find", actionPerformed=self.show_find_dialog)
            toolbar.add(find_btn, BorderLayout.EAST)

            self.panel.add(toolbar, BorderLayout.NORTH)

            # ---- terminal text area ----
            self.terminal = JTextArea()
            self.terminal.setEditable(True)
            self.terminal.setBackground(Color.BLACK)
            self.terminal.setForeground(Color(0x00, 0xFF, 0x00))
            self.terminal.setCaretColor(Color.GREEN)
            self.terminal.setFont(Font("Monaco", Font.PLAIN, self.font_size))

            doc = self.terminal.getDocument()
            if isinstance(doc, AbstractDocument):
                doc.setDocumentFilter(TerminalDocumentFilter(self))
            else:
                callbacks.printError("Document is not AbstractDocument; filter not installed.")
            self.terminal.setNavigationFilter(TerminalNavigationFilter(self))
            self.terminal.addKeyListener(TerminalKeyListener(self))

            scroll = JScrollPane(self.terminal)
            self.panel.add(scroll, BorderLayout.CENTER)

            # ---- keyboard shortcuts ----
            self.bind_global_keys()

            self._append_direct("Burp Terminal ready.\nClick 'Start Shell' to begin.\n")
        except Exception as e:
            callbacks.printError("UI construction failed: " + str(e))
            return

        try:
            callbacks.addSuiteTab(self)
        except Exception as e:
            callbacks.printError("addSuiteTab failed: " + str(e))

    # ---- ITab ----
    def getTabCaption(self):
        return "Terminal"

    def getUiComponent(self):
        return self.panel

    # ---- keyboard shortcuts ----
    def bind_global_keys(self):
        try:
            input_map = self.panel.getInputMap(JComponent.WHEN_IN_FOCUSED_WINDOW)
            action_map = self.panel.getActionMap()
            input_map.put(KeyStroke.getKeyStroke("meta EQUALS"), "font_inc")
            action_map.put("font_inc", FontSizeAction(self.increase_font))
            input_map.put(KeyStroke.getKeyStroke("meta MINUS"), "font_dec")
            action_map.put("font_dec", FontSizeAction(self.decrease_font))
            input_map.put(KeyStroke.getKeyStroke("meta F"), "find")
            action_map.put("find", FontSizeAction(self.show_find_dialog))
            input_map.put(KeyStroke.getKeyStroke("meta G"), "find_next")
            action_map.put("find_next", FontSizeAction(self.find_next))
        except Exception as e:
            self._callbacks.printError("bind_global_keys: " + str(e))

    def increase_font(self, event=None):
        if self.font_size < 30:
            self.font_size += 2
            self.update_font()

    def decrease_font(self, event=None):
        if self.font_size > 8:
            self.font_size -= 2
            self.update_font()

    def update_font(self):
        self.terminal.setFont(Font("Monaco", Font.PLAIN, self.font_size))

    # ---- snippets (popup menu) ----
    def _load_snippets(self):
        try:
            raw = self._callbacks.loadExtensionSetting("snippets")
            if raw is None:
                return []
            return eval(raw)
        except:
            return []

    def _save_snippets(self):
        self._callbacks.saveExtensionSetting("snippets", repr(self.snippets))

    def _show_snippets_popup(self, event):
        self.snippets_popup.show(self.snippets_btn, 0, self.snippets_btn.getHeight())

    def _rebuild_snippets_popup(self):
        self.snippets_popup.removeAll()
        add_item = JMenuItem("Add Snippet...", actionPerformed=self._add_snippet)
        self.snippets_popup.add(add_item)
        if self.snippets:
            self.snippets_popup.addSeparator()
            for i, snippet in enumerate(self.snippets):
                item = JMenuItem(snippet, actionPerformed=self._insert_snippet)
                item.putClientProperty("snippet_index", i)
                self.snippets_popup.add(item)

    def _add_snippet(self, event):
        snippet = JOptionPane.showInputDialog(self.panel, "Enter command snippet:", "Add Snippet", JOptionPane.PLAIN_MESSAGE)
        if snippet and snippet.strip():
            self.snippets.append(snippet.strip())
            self._save_snippets()
            self._rebuild_snippets_popup()

    def _insert_snippet(self, event):
        item = event.getSource()
        idx = item.getClientProperty("snippet_index")
        if idx is not None and idx < len(self.snippets):
            snippet = self.snippets[idx]
            doc = self.terminal.getDocument()
            try:
                doc.insertString(self.prompt_start, snippet, None)
            except Exception as e:
                self._callbacks.printError("Insert snippet: " + str(e))

    # ---- shell startup ----
    def start_shell(self, event=None):
        if self.shell_process is not None:
            self._append_direct("Shell already running.\n")
            return
        shells = ["/bin/zsh", "/bin/bash", "/bin/sh"]
        shell_choice = JOptionPane.showInputDialog(
            self.panel, "Select shell:", "Shell",
            JOptionPane.QUESTION_MESSAGE, None, shells, shells[0]
        )
        if shell_choice is None:
            return
        shell_cmd = str(shell_choice)
        if "bash" in shell_cmd:
            args = ["--norc"]
        elif "zsh" in shell_cmd:
            args = ["-f"]
        else:
            args = []

        try:
            pb = ProcessBuilder([shell_cmd] + args)
            home_dir = File(System.getProperty("user.home"))
            pb.directory(home_dir)
            env = pb.environment()
            env.put("TERM", "dumb")
            self.shell_process = pb.start()

            self.stdin_writer = PrintWriter(OutputStreamWriter(self.shell_process.getOutputStream()))

            class StdoutReader(Runnable):
                def run(self_outer):
                    reader = BufferedReader(InputStreamReader(self.shell_process.getInputStream()))
                    try:
                        while True:
                            line = reader.readLine()
                            if line is None:
                                break
                            self._process_output_line(line)
                    except Exception as e:
                        self._callbacks.printError("stdout: " + str(e))

            class StderrReader(Runnable):
                def run(self_outer):
                    reader = BufferedReader(InputStreamReader(self.shell_process.getErrorStream()))
                    try:
                        while True:
                            line = reader.readLine()
                            if line is None:
                                break
                            self._append_text(line + "\n")
                    except Exception as e:
                        self._callbacks.printError("stderr: " + str(e))

            Thread(StdoutReader()).start()
            Thread(StderrReader()).start()

            self._send_raw("echo " + self.sentinel + "$(pwd)__0\n")
        except Exception as e:
            self._callbacks.printError("Failed to start shell: " + str(e))
            self._append_direct("Error starting shell.\n")

    def _send_raw(self, text):
        if self.stdin_writer is not None:
            self.stdin_writer.write(text)
            self.stdin_writer.flush()

    # ---- output parsing ----
    def _process_output_line(self, line):
        if self.command_running:
            if line.startswith(self.sentinel):
                parts = line[len(self.sentinel):].rsplit("__", 1)
                if len(parts) == 2:
                    self.current_dir = parts[0]
                    self.command_running = False
                    self._show_prompt()
            else:
                self._append_text(line + "\n")
        else:
            if line.startswith(self.sentinel):
                parts = line[len(self.sentinel):].rsplit("__", 1)
                if len(parts) == 2:
                    self.current_dir = parts[0]
                    self.shell_ready = True
                    self._show_prompt()
            else:
                self._append_text(line + "\n")

    # ---- prompt (EDT-atomic) ----
    def _show_prompt(self):
        dir_name = self.current_dir.rstrip("/").split("/")[-1] or "/"
        prompt = "-> " + dir_name + " $ "
        def do_show():
            self.terminal.append(prompt)
            self.prompt_start = self.terminal.getDocument().getLength()
            self.terminal.setCaretPosition(self.prompt_start)
            self.terminal.setEditable(True)
            self.terminal.requestFocus()
        SwingUtilities.invokeLater(do_show)

    # ---- command execution (Enter) ----
    def execute_current_line(self):
        if not self.shell_ready or self.command_running:
            return
        doc = self.terminal.getDocument()
        length = doc.getLength()
        if length <= self.prompt_start:
            return
        try:
            cmd = doc.getText(self.prompt_start, length - self.prompt_start)
        except:
            return
        cmd = cmd.strip()
        if cmd == "":
            return
        self._append_text("\n")
        self.command_running = True
        full_cmd = cmd + "\necho " + self.sentinel + "$(pwd)__$?\n"
        self._send_raw(full_cmd)
        try:
            doc.remove(self.prompt_start, length - self.prompt_start)
        except:
            pass

    # ---- thread-safe output ----
    def _append_text(self, text):
        def do_append():
            self.terminal.append(text)
        SwingUtilities.invokeLater(do_append)

    def _append_direct(self, text):
        self.terminal.append(text)

    # ---- search ----
    def show_find_dialog(self, event=None):
        search_str = JOptionPane.showInputDialog(self.panel, "Find:", "Search", JOptionPane.PLAIN_MESSAGE)
        if search_str and search_str.strip():
            self.search_term = search_str
            self.last_search_pos = self.terminal.getCaretPosition()
            self.find_next()

    def find_next(self, event=None):
        if not self.search_term:
            self.show_find_dialog()
            return
        text = self.terminal.getText()
        if not text:
            return
        idx = text.find(self.search_term, self.last_search_pos)
        if idx == -1:
            idx = text.find(self.search_term, 0)
            if idx == -1:
                return
        self.terminal.setCaretPosition(idx)
        self.terminal.moveCaretPosition(idx + len(self.search_term))
        self.terminal.requestFocus()
        self.last_search_pos = idx + len(self.search_term)
