"""Render the separately selected cleanup Job; this command does not apply it."""
import argparse
import json

from render_gitops import render_cleanup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--driver-image', required=True)
    parser.add_argument('--secret-name', required=True)
    args = parser.parse_args()
    print(json.dumps(render_cleanup(args.driver_image, args.secret_name), indent=2))


if __name__ == '__main__':
    main()
