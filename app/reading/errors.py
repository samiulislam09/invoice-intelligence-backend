class UnreadableFile(Exception):
    """The file can't be processed and retrying won't help. The message is shown to the user."""
