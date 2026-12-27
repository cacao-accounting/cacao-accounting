# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 William José Moreno Reyes

"""Errors shared by the payment unapplication services."""


class PaymentUnapplicationError(ValueError):
    """The historical evidence does not support a safe unapplication."""
