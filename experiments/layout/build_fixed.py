"""The package that carries both reference fixes: the toolbar wrap and room for the two icon buttons' labels. No model request."""
import build_variants as base

INDEX = base.PAGES+'Index.ets'
# The default button padding is 16 vp on each side, which leaves 2 vp of a 34 vp button for its text.
LABELS = [
    (INDEX, "Button('×')\n              .height(26)\n              .width(34)\n", "Button('×')\n              .height(26)\n              .width(34)\n              .padding(0)\n"),
    (INDEX, "Button(this.store.syncing ? '…' : '⟳')\n            .height(26)\n            .width(34)\n",
     "Button(this.store.syncing ? '…' : '⟳')\n            .height(26)\n            .width(34)\n            .padding(0)\n"),
]
if __name__ == '__main__':
    base.VARIANTS['fixed'] = base.TOOLBAR + LABELS
    base.build('fixed')
