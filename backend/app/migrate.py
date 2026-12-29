"""Run database schema setup and seed data before an API deployment."""

from .main import install_repository_lock, migrate_and_seed


def main():
    migrate_and_seed()
    install_repository_lock()


if __name__ == "__main__":
    main()
