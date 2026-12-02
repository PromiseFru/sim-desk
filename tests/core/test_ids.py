# SPDX-License-Identifier: GPL-3.0-or-later
from simdesk.core.ids import object_id, sms_path


def test_object_id_is_the_number_ending_the_path():
    assert object_id("/org/freedesktop/ModemManager1/SMS/3") == "3"


def test_sms_path_turns_a_number_into_a_path():
    assert sms_path("3") == "/org/freedesktop/ModemManager1/SMS/3"


def test_sms_path_keeps_a_path():
    path = "/org/freedesktop/ModemManager1/SMS/3"

    assert sms_path(path) == path
