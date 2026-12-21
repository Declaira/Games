import argparse
import logging
import sys

from scrapers import football, onepiece, pokemon

SCRAPERS = {
    "football": football.run,
    "pokemon": pokemon.run,
    "onepiece": onepiece.run,
}


def setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Lanceur modulaire par domaine")
    parser.add_argument(
        "--domain",
        choices=["all", *SCRAPERS.keys()],
        default="all",
        help="Domaine à exécuter séparément",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limite le nombre d'éléments traités (utile pour déboguer)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Active les logs détaillés",
    )
    args = parser.parse_args()

    setup_logging(args.verbose)
    targets = list(SCRAPERS.keys()) if args.domain == "all" else [args.domain]

    failures = []
    for name in targets:
        log = logging.getLogger(f"cli.{name}")
        log.info("=== Démarrage du scraper : %s ===", name)
        try:
            SCRAPERS[name](limit=args.limit)
            log.info("=== Terminé avec succès : %s ===", name)
        except Exception:
            log.exception("=== Échec sur le domaine : %s ===", name)
            failures.append(name)

    if failures:
        logging.error("Domaines en erreur : %s", ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())