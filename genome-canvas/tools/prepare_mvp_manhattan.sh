#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 3 || $# -gt 4 ]]; then
  echo "Usage: $0 SOURCE_SUMSTATS HG19_TO_HG38_CHAIN OUTPUT_GWAS_GZ [THREADS]" >&2
  echo "SOURCE_SUMSTATS may be plain text or gzip/BGZF compressed." >&2
  exit 2
fi

source_file="$1"
chain_file="$2"
output_file="$3"
threads="${4:-4}"

[[ -r "$source_file" ]] || { echo "Cannot read source: $source_file" >&2; exit 1; }
[[ -r "$chain_file" ]] || { echo "Cannot read chain: $chain_file" >&2; exit 1; }
[[ "$output_file" == *.gwas.gz ]] || { echo "Output must end in .gwas.gz" >&2; exit 2; }
[[ "$threads" =~ ^[1-9][0-9]*$ ]] || { echo "THREADS must be a positive integer" >&2; exit 2; }

for program in gzip awk liftOver sort tabix mkfifo; do
  command -v "$program" >/dev/null 2>&1 || { echo "Missing required program: $program" >&2; exit 1; }
done
if [[ -x /usr/bin/bgzip ]]; then
  bgzip_command=(/usr/bin/bgzip -@ "$threads" -c)
elif command -v bgzip >/dev/null 2>&1; then
  bgzip_command=(bgzip -c)
else
  echo "Missing required program: bgzip" >&2
  exit 1
fi

output_dir="$(cd "$(dirname "$output_file")" && pwd)"
output_name="$(basename "$output_file")"
work_dir="$(mktemp -d /tmp/genome-canvas-mvp-liftover.XXXXXX)"
bed_pipe="$work_dir/hg19.bed.pipe"
mapped_bed="$work_dir/mapped.hg38.bed"
unmapped_bed="$work_dir/unmapped.hg19.bed"
temporary_output="$output_dir/.${output_name}.partial.gwas.gz"

cleanup() {
  rm -f "$bed_pipe" "$temporary_output" "${temporary_output}.tbi"
  rm -rf "$work_dir"
}
trap cleanup EXIT INT TERM

mkfifo "$bed_pipe"
echo "[1/4] Converting MVP rows to hg19 BED and running liftOver..." >&2
# `gzip -dcf` reads gzip (and BGZF) sources and passes plain text through unchanged.
# The BED is BED6+ (name = rsid, score 0, strand "+") and liftOver runs with -bedPlus=6: only then does it
# rewrite the strand column, to "-" where the variant lands on an inverted chain block (with -bedPlus=3 the
# extra columns are copied as they are and the strand is lost).
(
  gzip -dcf "$source_file" | awk 'BEGIN { FS=OFS="\t" }
    NR == 1 { next }
    NF >= 9 && $2 ~ /^[0-9]+$/ {
      chrom=$1
      if (chrom == "23") chrom="X"
      else if (chrom == "24") chrom="Y"
      else if (chrom == "25" || chrom == "M") chrom="MT"
      if (chrom !~ /^chr/) chrom="chr" chrom
      print chrom, $2 - 1, $2, $3, 0, "+", $4, $5, $6, $7, $8, $9, $1, $2
    }'
) > "$bed_pipe" &
producer_pid=$!

if ! liftOver -bedPlus=6 -tab "$bed_pipe" "$chain_file" "$mapped_bed" "$unmapped_bed"; then
  wait "$producer_pid" || true
  exit 1
fi
wait "$producer_pid"

echo "[2/4] Sorting mapped hg38 variants..." >&2
LC_ALL=C sort --parallel="$threads" -S 2G -T "$work_dir" -k1,1V -k2,2n "$mapped_bed" > "$work_dir/mapped.sorted.hg38.bed"

echo "[3/4] Writing BGZF GWAS table..." >&2
# The source's beta is the effect of its `ref` column, not of `alt` (its `ref` is not the genome's reference
# either: 56 % of its SNPs have `alt` = the hg38 base). Evidence: at variants with p < 5e-8 in both MVP and
# Aragam 2022 (GCST90132314), 11,828 of 11,828 betas agree in sign when MVP's beta is read as the effect of its
# `ref`, and none when read as the effect of its `alt` (24,778 of 24,778 at p < 1e-5); e.g. SMAD3 rs17293632 is
# reported ref=T alt=C beta=-0.056, and Aragam gives T beta=-0.058. Genome Canvas reads `beta` as the effect of
# `alt`, so the source's `ref` (the effect allele) is written as `alt` and its `alt` as `ref`, with beta unchanged.
# (The served track additionally puts the hg38 base in `ref`, negating beta where that swaps the alleles back.)
# Where liftOver put a variant on the minus strand, both alleles are written as their hg38 (reverse) complements;
# the effect allele is complemented together with its partner, so beta keeps its sign. Alleles that are not plain
# sequence (".", the source's empty allele of some indels) are left as they are.
# Minus-strand variants with a multi-base allele get "." for both alleles (left-anchoring them needs the hg38 FASTA).
{
  printf 'chromosome\tposition\trsid\tpvalue\tneg_log_pvalue\tref\talt\tbeta\tstderr_beta\talt_allele_freq\thg19_locus\n'
  awk 'BEGIN {
      FS=OFS="\t"; ln10=2.302585092994046
      split("A C G T N a c g t n", base, " "); split("T G C A N t g c a n", complement_of, " ")
      for (i in base) complement[base[i]]=complement_of[i]
    }
    function reverse_complement(allele,    result, i) {
      if (allele !~ /^[ACGTNacgtn]+$/) return allele
      result=""
      for (i = length(allele); i >= 1; i--) result=result complement[substr(allele, i, 1)]
      return result
    }
    NF >= 14 {
      source_ref=$7; source_alt=$8
      if ($6 == "-" && (length(source_ref) > 1 || length(source_alt) > 1)) { source_ref="."; source_alt="." }
      else if ($6 == "-") { source_ref=reverse_complement(source_ref); source_alt=reverse_complement(source_alt) }
      p=exp(-($9 + 0) * ln10)
      printf "%s\t%d\t%s\t%.12g\t%s\t%s\t%s\t%s\t%s\t%s\t%s:%s\n", $1, $2 + 1, $4, p, $9, source_alt, source_ref, $10, $11, $12, $13, $14
    }' "$work_dir/mapped.sorted.hg38.bed"
} | "${bgzip_command[@]}" > "$temporary_output"

echo "[4/4] Building Tabix index..." >&2
tabix -f -S 1 -s 1 -b 2 -e 2 "$temporary_output"
mv "$temporary_output" "$output_file"
mv "${temporary_output}.tbi" "${output_file}.tbi"
chmod 664 "$output_file" "${output_file}.tbi"

mapped_count="$(wc -l < "$mapped_bed")"
unmapped_count="$(awk '!/^#/ && NF >= 3 { count += 1 } END { print count + 0 }' "$unmapped_bed")"
echo "Done: $output_file" >&2
echo "Mapped variants: $mapped_count; unmapped variants: $unmapped_count" >&2
trap - EXIT INT TERM
rm -rf "$work_dir"
