"""
Pipeline timing instrumentation.

Tracks per-stage timing in the JobHunter pipeline and prints
a formatted breakdown at the end.
"""

import time
from dataclasses import dataclass, field


@dataclass
class TimingEntry:
    name: str
    start: float = 0.0
    end: float = 0.0
    children: list["TimingEntry"] = field(default_factory=list)

    @property
    def elapsed(self) -> float:
        return self.end - self.start if self.end else time.time() - self.start


class PipelineTimer:
    """Hierarchical timing tracker for the pipeline."""

    def __init__(self):
        self.root = TimingEntry(name="Total Pipeline")
        self.root.start = time.time()
        self._stack: list[TimingEntry] = [self.root]

    def start(self, name: str) -> TimingEntry:
        """Start timing a named stage."""
        entry = TimingEntry(name=name, start=time.time())
        self._stack[-1].children.append(entry)
        self._stack.append(entry)
        return entry

    def stop(self, name: str | None = None):
        """Stop timing the current (or named) stage."""
        if len(self._stack) <= 1:
            return
        if name:
            # Find and close the named entry
            for i in range(len(self._stack) - 1, 0, -1):
                if self._stack[i].name == name:
                    self._stack[i].end = time.time()
                    self._stack.pop(i)
                    return
        else:
            self._stack[-1].end = time.time()
            self._stack.pop()

    def finish(self):
        """Close all open timers."""
        now = time.time()
        for entry in self._stack:
            if not entry.end:
                entry.end = now
        self._stack = [self.root]

    def format(self) -> str:
        """Format the timing breakdown as a tree string."""
        self.finish()
        lines = [f"\n⏱️  Pipeline timing breakdown:"]
        lines.append(f"   Total: {self.root.elapsed:.1f}s")

        for i, child in enumerate(self.root.children):
            is_last = i == len(self.root.children) - 1
            prefix = "└" if is_last else "├"
            lines.append(f"   {prefix} {child.name}: {child.elapsed:.1f}s")
            for j, grandchild in enumerate(child.children):
                gc_last = j == len(child.children) - 1
                vert = " " if is_last else "│"
                gc_prefix = "└" if gc_last else "├"
                lines.append(f"   {vert} {gc_prefix} {grandchild.name}: {grandchild.elapsed:.1f}s")

        return "\n".join(lines)
