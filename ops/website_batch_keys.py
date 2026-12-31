"""Prepare a website batch API key offline in a private JSON handoff."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import secrets

from ops.website_enquiry_keys import private_destination, write_handoff
from services.website_enquiries import hash_key, valid_text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--institute-id', type=int, required=True)
    parser.add_argument('--label', required=True, help='Non-personal key label')
    parser.add_argument('--out', type=Path, required=True, help='New file in a private POSIX directory outside Git')
    parser.add_argument('--rotate-key-id', type=int, help='Previous batch key ID for the same institute')
    args = parser.parse_args(argv)
    try:
        label = args.label.strip()
        if args.institute_id <= 0 or (args.rotate_key_id is not None and args.rotate_key_id <= 0):
            raise ValueError
        if not label or not valid_text(label, 120):
            raise ValueError
        path = private_destination(args.out)
        key = secrets.token_urlsafe(32)
        write_handoff(path, dict(
            institute_id=args.institute_id, label=label, key=key, key_hash=hash_key(key),
            replaces_key_id=args.rotate_key_id,
            created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
        ))
    except (OSError, ValueError):
        parser.exit(2, 'Batch key preparation failed. Check the private output destination.\n')
    print('Batch key handoff prepared in the private output file.')


if __name__ == '__main__':
    main()
