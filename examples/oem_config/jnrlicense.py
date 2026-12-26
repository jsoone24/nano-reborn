# SPDX-FileCopyrightText: Copyright (c) 2019 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
# 1. Redistributions of source code must retain the above copyright notice, this
# list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright notice,
# this list of conditions and the following disclaimer in the documentation
# and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its
# contributors may be used to endorse or promote products derived from
# this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

#
# Nano Reborn: license page of the first-boot setup (oem-config plugin).
# Adapted from NVIDIA nvidia-l4t-oem-config 32.7.6 /usr/lib/ubiquity/plugins/nvlicense.py (license above).
# Changes: the documents come from /usr/share/doc/nano-reborn/licenses (this image's notice), are read
# in place (no /tmp copies), PyGObject keyword constructors and Gtk.Box replace deprecated forms, the dialog
# uses a named Close button; the text frontend shows the same notice through jnrlicense-debconf.

import os

from ubiquity import plugin

# Plugin settings (stock: first page, before language)
NAME = 'jnrlicense'
AFTER = None
WEIGHT = 30
HIDDEN = 'tasks'

LICENSE_DIR = '/usr/share/doc/nano-reborn/licenses'


def license_files():
    try:
        names = sorted(n for n in os.listdir(LICENSE_DIR) if n.endswith('.txt'))
    except OSError:
        return []
    return [os.path.join(LICENSE_DIR, n) for n in names]


class PageGtk(plugin.PluginUI):
    accepted = False

    def __init__(self, controller, *args, **kwargs):
        from gi.repository import Gtk
        self.controller = controller
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        label = Gtk.Label(label='Please review and accept the following licenses')
        container.pack_start(label, False, False, 20)
        for path in license_files():
            button = Gtk.Button(label=os.path.basename(path)[:-len('.txt')])
            button.connect('clicked', self.on_button_clicked, path)
            container.pack_start(button, False, False, 2)
        checkbox = Gtk.CheckButton(label='I accept the terms of these licenses')
        checkbox.connect('toggled', self.accept)
        container.pack_end(checkbox, False, False, 20)
        container.show_all()
        self.page = container
        self.plugin_widgets = self.page

    def on_button_clicked(self, widget, path):
        from gi.repository import Gtk
        dialog = Gtk.Dialog(title=os.path.basename(path)[:-len('.txt')], transient_for=widget.get_toplevel(), modal=True)
        dialog.add_button('_Close', Gtk.ResponseType.CLOSE)
        dialog.set_size_request(640, 520)
        with open(path, encoding='utf-8', errors='replace') as f:
            text = Gtk.TextBuffer()
            text.set_text(f.read())
        view = Gtk.TextView(buffer=text)
        view.set_editable(False)
        view.set_wrap_mode(Gtk.WrapMode.WORD)
        scroll = Gtk.ScrolledWindow()
        scroll.set_border_width(10)
        scroll.add(view)
        dialog.get_content_area().pack_start(scroll, True, True, 0)
        scroll.show_all()
        dialog.run()
        dialog.destroy()
        return True

    def accept(self, box):
        self.accepted = box.get_active()
        self.controller.allow_go_forward(self.accepted)


class PageDebconf(plugin.PluginUI):
    plugin_title = 'ubiquity/text/jnrlicense_heading_label'

    def __init__(self, controller, *args, **kwargs):
        self.controller = controller


class Page(plugin.Plugin):
    def prepare(self, unfiltered=False):
        if os.environ.get('UBIQUITY_FRONTEND', None) == 'debconf_ui':
            return ['/usr/lib/nano-reborn/oem-config/jnrlicense-debconf']
        # Continue stays disabled until the box is ticked (stock behaviour)
        self.ui.controller.allow_go_forward(self.ui.accepted)
        return plugin.Plugin.prepare(self, unfiltered=unfiltered)
