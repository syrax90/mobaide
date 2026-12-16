"""Rich answers: cards that a coding agent adds to its chat answer.

A card is one A2UI v1.0 surface limited to the Mobaide card catalog
(:mod:`.catalog`). The coding agent sends it through the ``show_card`` tool
of a small MCP server (:mod:`.server`) that Mobaide lends to one chat session
(:mod:`.lend`). The checker (:mod:`.checker`) decides whether a card may be
shown: a card is model output and never trusted.

Importing this package loads nothing: the session imports only
:mod:`.lend`, and the tool server loads the checker at its first call.
"""
