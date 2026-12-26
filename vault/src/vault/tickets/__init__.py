"""Part 4, vault side: decides whether a ticket lets a browser in."""

from vault.tickets.verifier import create_ticket_verifier

__all__ = ["create_ticket_verifier"]
