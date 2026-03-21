import pyte


class ScreenRenderer:
    """pyte 終端機渲染器，只輸出有變動的行（dirty lines）"""

    def __init__(self, cols: int = 220, rows: int = 50):
        self.screen = pyte.Screen(cols, rows)
        self.stream = pyte.Stream(self.screen)
        self._prev_display: list[str] = [""] * rows

    def feed(self, text: str) -> str:
        """輸入原始 PTY 資料，回傳有變動的行（合併成字串）"""
        self.stream.feed(text)
        new_lines: list[str] = []
        for y in sorted(self.screen.dirty):
            line = self.screen.display[y].rstrip()
            if line != self._prev_display[y]:
                new_lines.append(line)
                self._prev_display[y] = line
        self.screen.dirty.clear()
        return "\n".join(new_lines)

    def reset_tracking(self):
        """確認提示處理完後呼叫。
        只清空比對基準（_prev_display），不重置 pyte screen 狀態機。
        - 不重置 screen：保留 Ink TUI 的增量更新能力，避免畫面渲染中斷。
        - 清空 _prev_display：讓後續出現相同文字的提示也能被偵測為「新內容」。
        """
        self._prev_display = [""] * len(self._prev_display)
        self.screen.dirty.clear()
