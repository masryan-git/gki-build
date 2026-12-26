#!/usr/bin/env python3
"""Buat governor xosutil dari schedutil. Jalankan di folder kernel 'common'."""
import re, pathlib

def sub(s, old, new, label, regex=False):
    n = len(re.findall(old, s)) if regex else s.count(old)
    assert n, f"xosutil: pola '{label}' tidak ditemukan"
    return re.sub(old, lambda m: new, s) if regex else s.replace(old, new)

src = pathlib.Path('kernel/sched/cpufreq_schedutil.c')
s = src.read_text()

# Buang bagian yang simbolnya tidak boleh ganda
end = re.search(r'^cpufreq_governor_init\(schedutil_gov\);\n', s, re.M)
assert end, "xosutil: cpufreq_governor_init tidak ditemukan"
s = s[:end.end()]
s = re.sub(r'#ifdef CONFIG_CPU_FREQ_DEFAULT_GOV_SCHEDUTIL\n.*?#endif\n', '', s, flags=re.S)
s = re.sub(r'^unsigned long schedutil_cpu_util\([^;{]*\)\n\{.*?^\}\n', '', s, flags=re.S | re.M)
s = re.sub(r'^EXPORT_\w+\(.*\n', '', s, flags=re.M)
# Hook vendor khusus schedutil memakai tipe struct aslinya
s = re.sub(r'^[ \t]*trace_android_\w*sugov\w*\([^;]*\);\n', '', s, flags=re.M)

s = re.sub(r'\bto_sugov_', 'to_xosu_', s)
s = re.sub(r'\bsugov_', 'xosu_', s)
s = re.sub(r'"sugov', '"xosu', s)
s = re.sub(r'\bschedutil_gov\b', 'xosutil_gov', s)
s = re.sub(r'^static (struct cpufreq_governor xosutil_gov)', r'\1', s, flags=re.M)
s = sub(s, r'\.name\s*=\s*"schedutil"', '.name\t\t\t= "xosutil"', 'nama governor', True)

s = sub(s, r'unsigned int\s+rate_limit_us;',
        'unsigned int\t\tup_rate_limit_us;\n\tunsigned int\t\tdown_rate_limit_us;', 'tunables', True)
s = sub(s, r's64\s+freq_update_delay_ns;',
        's64\t\t\tfreq_update_delay_ns;\n\ts64\t\t\tup_delay_ns;\n\ts64\t\t\tdown_delay_ns;', 'delay', True)

# Tahan kenaikan/penurunan sesuai batasnya masing-masing
hold = '''static bool xosu_hold(struct xosu_policy *sg_policy, u64 time,
		      unsigned int next_freq)
{
	unsigned int cur = sg_policy->next_freq;
	s64 delta = time - sg_policy->last_freq_update_time;

	if (sg_policy->need_freq_update || cur < sg_policy->policy->min ||
	    cur > sg_policy->policy->max)
		return false;

	if ((next_freq > cur && delta < sg_policy->up_delay_ns) ||
	    (next_freq < cur && delta < sg_policy->down_delay_ns)) {
		sg_policy->cached_raw_freq = 0;
		return true;
	}
	return false;
}

'''
m = re.search(r'^static bool xosu_update_next_freq\([^{]*\{\n', s, re.M)
assert m, "xosutil: xosu_update_next_freq tidak ditemukan"
s = s[:m.start()] + hold + m.group(0) + '\tif (xosu_hold(sg_policy, time, next_freq))\n\t\treturn false;\n\n' + s[m.end():]

# sysfs
attrs = '''static void xosu_set_delays(struct xosu_policy *sg_policy)
{
	struct xosu_tunables *t = sg_policy->tunables;

	sg_policy->up_delay_ns = (s64)t->up_rate_limit_us * NSEC_PER_USEC;
	sg_policy->down_delay_ns = (s64)t->down_rate_limit_us * NSEC_PER_USEC;
	sg_policy->freq_update_delay_ns = min(sg_policy->up_delay_ns,
					      sg_policy->down_delay_ns);
}

#define XOSU_RATE(_name)						\\
static ssize_t _name##_show(struct gov_attr_set *attr_set, char *buf)	\\
{									\\
	return sprintf(buf, "%u\\n", to_xosu_tunables(attr_set)->_name);	\\
}									\\
static ssize_t _name##_store(struct gov_attr_set *attr_set,		\\
			     const char *buf, size_t count)		\\
{									\\
	struct xosu_policy *sg_policy;					\\
	unsigned int val;						\\
									\\
	if (kstrtouint(buf, 10, &val))					\\
		return -EINVAL;						\\
	to_xosu_tunables(attr_set)->_name = val;			\\
	list_for_each_entry(sg_policy, &attr_set->policy_list, tunables_hook) \\
		xosu_set_delays(sg_policy);				\\
	return count;							\\
}									\\
static struct governor_attr _name = __ATTR_RW(_name)

XOSU_RATE(up_rate_limit_us);
XOSU_RATE(down_rate_limit_us);

static ssize_t cluster_show(struct gov_attr_set *attr_set, char *buf)
{
	struct xosu_policy *sg_policy = list_first_entry(&attr_set->policy_list,
					struct xosu_policy, tunables_hook);
	unsigned int cpu = sg_policy->policy->cpu;

	return sprintf(buf, "%s\\n", cpu < 4 ? "little" : cpu < 7 ? "mid" : "monster");
}
static struct governor_attr cluster = __ATTR_RO(cluster);
'''
m = re.search(r'^static ssize_t\s+rate_limit_us_show\(.*?__ATTR_RW\(rate_limit_us\);\n', s, re.S | re.M)
assert m, "xosutil: blok rate_limit_us tidak ditemukan"
s = s[:m.start()] + attrs + s[m.end():]
s = sub(s, '&rate_limit_us.attr,',
        '&up_rate_limit_us.attr,\n\t&down_rate_limit_us.attr,\n\t&cluster.attr,', 'daftar atribut')

# Nilai awal per cluster (Dimensity 8050: CPU 0-3, 4-6, 7)
s = sub(s, r'tunables->rate_limit_us\s*=[^;]*;',
        'tunables->up_rate_limit_us = policy->cpu < 7 ? 8000 : 4000;\n'
        '\ttunables->down_rate_limit_us = policy->cpu < 4 ? 8000 :\n'
        '\t\t\t\t       policy->cpu < 7 ? 12000 : 30000;', 'nilai awal', True)
# LTS baru memakai helper atau cast (s64); tangani semua bentuk
s = re.sub(r'^static void xosu_update_rate_limit_us\(.*?^\}\n', '', s, flags=re.S | re.M)
s, a = re.subn(r'\bxosu_update_rate_limit_us\(\s*sg_policy\s*\);',
               'xosu_set_delays(sg_policy);', s)
s, b = re.subn(r'sg_policy->freq_update_delay_ns\s*=\s*[^;]*\brate_limit_us\b[^;]*;',
               'xosu_set_delays(sg_policy);', s)
if not a + b:
    print(s[s.find('static int xosu_start'):][:1500])
    raise SystemExit("xosutil: pola 'start' tidak ditemukan")
sisa = [l for l in s.splitlines() if re.search(r'(->|&)rate_limit_us\b', l)]
assert not sisa, f"xosutil: masih ada rate_limit_us: {sisa}"

# Deklarasi awal: xosu_set_delays bisa dipanggil sebelum definisinya
m = re.search(r'^struct xosu_policy \{.*?^\};\n', s, re.S | re.M)
assert m, "xosutil: struct xosu_policy tidak ditemukan"
s = s[:m.end()] + '\nstatic void xosu_set_delays(struct xosu_policy *sg_policy);\n' + s[m.end():]
# ATTRIBUTE_GROUPS(sugov) tidak punya garis bawah, jadi diganti terpisah
s = re.sub(r'\bATTRIBUTE_GROUPS\(sugov\)', 'ATTRIBUTE_GROUPS(xosu)', s)

pathlib.Path('kernel/sched/cpufreq_xosutil.c').write_text(s)
with open('kernel/sched/Makefile', 'a') as f:
    f.write('obj-$(CONFIG_CPU_FREQ_GOV_SCHEDUTIL) += cpufreq_xosutil.o\n')

# Agar Energy Aware Scheduling tetap aktif saat xosutil dipakai.
# Deklarasi ditaruh di akhir sched.h supaya terlihat oleh semua file sched.
with open('kernel/sched/sched.h', 'a') as f:
    f.write('\nextern struct cpufreq_governor xosutil_gov;\n')

def ganti(m):
    x, op = m.group(1), m.group(2)
    gabung = '&&' if op == '!=' else '||'
    return f'({x} {op} &schedutil_gov {gabung} {x} {op} &xosutil_gov)'

total = 0
for p in sorted(pathlib.Path('kernel/sched').glob('*.c')):
    if p.name == 'cpufreq_xosutil.c':
        continue
    o, n = re.subn(r'([A-Za-z_][\w>.-]*)\s*(==|!=)\s*&schedutil_gov\b', ganti, p.read_text())
    if n:
        p.write_text(o)
        print(f"xosutil: EAS dikaitkan di {p.name} ({n})")
        total += n
if not total:
    print("::warning::xosutil: cek EAS tidak ditemukan")
    for p in sorted(pathlib.Path('kernel/sched').glob('*.[ch]')):
        for no, l in enumerate(p.read_text().splitlines(), 1):
            if 'schedutil' in l and 'xosutil' not in p.name:
                print(f"{p.name}:{no}: {l.strip()}")
print("xosutil terpasang")
