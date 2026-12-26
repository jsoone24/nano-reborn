import importlib.util, re, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'kernel/patches/bsp-7.2/0009-tegra210-emc-l4t-dt-tables.patch'
DT = ROOT / 'kernel/patches/nvmap-integration-7.2/0004-pin-emc-and-car-phandles-for-uboot-emc-copy.patch'
CONV = ROOT / 'scripts/nvidia-modern-emc-l4t-to-upstream.py'


def converter():
    spec = importlib.util.spec_from_file_location('emc_conv', CONV)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class EmcL4tParser(unittest.TestCase):
    def test_kernel_field_table_equals_reference_converter(self):
        s = PATCH.read_text()
        kernel = re.findall(r'^\+\t(?:U32|ARRAY|STRING)\((\w+)(?:\[\d+\])?, "([^"]+)"\)', s, re.M)
        ref = converter().LAYOUT
        self.assertEqual(len(kernel), 75)
        self.assertEqual(len(ref), 75)
        # Same DT property, in the same struct order.
        self.assertEqual([p for _, p in kernel], [p for _, p, _ in ref])

    def test_strict_rejections_and_safe_default(self):
        s = PATCH.read_text()
        for needle in ['static_assert(ARRAY_SIZE(l4t_emc_fields) == 75);',
                       'static_assert(sizeof(struct tegra210_emc_timing) == 4928);',
                       'if (t->revision != L4T_EMC_REVISION)',
                       'derated L4T EMC rates differ from nominal',
                       'static unsigned int tegra210_emc_max_khz = 204000;',
                       'if (of_property_read_bool(np, "nvidia,use-ram-code")) {']:
            self.assertIn(needle, s)

    def test_bootloader_memory_region_ignored_for_l4t_node(self):
        # Seen on a Nano: cboot's copied memory-region <0x131 0x132> resolved
        # to unrelated nodes; the L4T marker must select the parser first.
        s = PATCH.read_text()
        i = s.index('+	if (of_property_read_bool(np, "nvidia,use-ram-code")) {')
        j = s.index('of_reserved_mem_device_init_by_name(emc->dev, np, "nominal");', i)
        self.assertLess(i, j)

    def test_user_visible_rates_follow_the_cap(self):
        # Seen on a Nano: debugfs still listed 1600 MHz while 1 of 2 was offered.
        s = PATCH.read_text()
        self.assertIn('+	for (i = 0; i < emc->provider.num_configs; i++)\n 		if (rate == emc->timings[i].rate * 1000UL)', s)
        self.assertIn('+	for (i = 0; i < emc->provider.num_configs; i++) {\n 		seq_printf(s, "%s%u", prefix, emc->timings[i].rate * 1000);', s)
        self.assertIn('/* The clock rate range follows the offered rates. */', s)

    def test_dt_pins_cboot_phandles(self):
        s = DT.read_text()
        self.assertIn('+&emc {\n+\tphandle = <0x21>;', s)
        self.assertIn('+&tegra_car {\n+\tphandle = <0x26>;', s)


if __name__ == '__main__':
    unittest.main()
