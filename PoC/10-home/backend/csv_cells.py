"""Serialize external text safely for spreadsheet CSV downloads."""
import unicodedata


def spreadsheet_cell(value):
    if isinstance(value, str):
        # Inspect the prefix only. Preserve the original spelling and spacing.
        prefix = value.lstrip().lstrip('\ufeff').lstrip()[:1]
        if (unicodedata.normalize('NFKC', prefix) in {'=', '+', '-', '@'}
                or value.startswith(('\t', '\r', '\n'))):
            return "'" + value
    return value
