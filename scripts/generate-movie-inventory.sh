#!/bin/sh

set -eu

repo_dir=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
db="$repo_dir/app-data/radarr/config/radarr.db"
physical_root=/mnt/media/Movies
output_dir="$repo_dir/reports"
raw=$(mktemp)
trap 'rm -f "$raw"' EXIT

mkdir -p "$output_dir"

sqlite3 -readonly -separator "|" "$db" <<'SQL' > "$raw"
SELECT
    replace(replace(replace(mm.Title, '|', '/'), char(9), ' '), char(10), ' '),
    coalesce(mm.Year, ''),
    replace(replace(replace(m.Path, '|', '/'), char(9), ' '), char(10), ' '),
    replace(replace(replace(coalesce(mf.RelativePath, ''), '|', '/'), char(9), ' '), char(10), ' '),
    coalesce(mf.Size, 0),
    coalesce(json_extract(mf.Quality, '$.quality.quality.name'), ''),
    coalesce(json_extract(mf.MediaInfo, '$.width'), 0),
    coalesce(json_extract(mf.MediaInfo, '$.height'), 0),
    coalesce(json_extract(mf.MediaInfo, '$.videoFormat'), ''),
    coalesce(json_extract(mf.MediaInfo, '$.audioFormat'), ''),
    coalesce(mm.Runtime, 0),
    coalesce(json_extract(mm.Ratings, '$.imdb.value'), ''),
    coalesce(json_extract(mm.Ratings, '$.imdb.votes'), 0),
    coalesce(json_extract(mm.Ratings, '$.metacritic.value'), ''),
    coalesce(json_extract(mm.Ratings, '$.rottenTomatoes.value'), ''),
    coalesce(mm.Popularity, 0)
FROM Movies m
JOIN MovieMetadata mm ON mm.Id = m.MovieMetadataId
LEFT JOIN MovieFiles mf ON mf.Id = m.MovieFileId
ORDER BY mm.SortTitle, mm.Year;
SQL

csv_escape() {
    printf '"%s"' "$(printf '%s' "$1" | tr '"' "'" )"
}

csv="$output_dir/movie-inventory.csv"
printf '%s\n' 'Title,Year,Storage,Quality,Resolution,Video Codec,Audio Codec,Size GiB,Average Mbps,IMDb,IMDb Votes,Metacritic,Rotten Tomatoes,TMDB Popularity,Recommendation,File' > "$csv"

total=0
physical=0
streaming=0
missing=0
keep=0
review=0

while IFS="|" read -r title year path relative size quality width height video audio runtime imdb imdb_votes metacritic rotten popularity; do
    total=$((total + 1))
    directory=${path##*/}
    physical_path="$physical_root/$directory"

    if [ -n "$relative" ] && [ -e "$physical_path/$relative" ]; then
        storage=Physical
        physical=$((physical + 1))
    elif [ -n "$relative" ] && [ -e "$path/$relative" ]; then
        storage=Streaming
        streaming=$((streaming + 1))
    else
        storage=Missing
        missing=$((missing + 1))
    fi

    if [ "$height" -ge 2000 ] 2>/dev/null; then
        resolution=2160p
    elif [ "$height" -ge 1000 ] 2>/dev/null; then
        resolution=1080p
    elif [ "$height" -ge 700 ] 2>/dev/null; then
        resolution=720p
    elif [ "$height" -gt 0 ] 2>/dev/null; then
        resolution="${height}p"
    else
        resolution=Unknown
    fi

    case "$relative" in
        *REMUX*|*Remux*|*remux*|*BDRemux*) remux=yes ;;
        *) remux=no ;;
    esac
    if [ -z "$quality" ]; then
        if [ "$remux" = yes ]; then
            quality="${resolution} Remux"
        elif [ "$resolution" != Unknown ]; then
            quality="$resolution"
        else
            quality=Unknown
        fi
    fi

    if [ "$runtime" -gt 0 ] 2>/dev/null && [ "$size" -gt 0 ] 2>/dev/null; then
        bitrate=$(awk -v bytes="$size" -v minutes="$runtime" 'BEGIN { printf "%.1f", bytes * 8 / (minutes * 60 * 1000000) }')
    else
        bitrate=""
    fi
    if [ "$size" -gt 0 ] 2>/dev/null; then
        gib=$(awk -v bytes="$size" 'BEGIN { printf "%.2f", bytes / 1073741824 }')
    else
        gib=""
    fi

    recommendation=STREAM
    case "$title|$year" in
        'Interstellar|2014'|'Oppenheimer|2023'|'Dune|2021'|'Dune: Part Two|2024') recommendation=KEEP ;;
        *)
            if [ "$storage" = Physical ]; then
                if [ "$remux" = yes ] || [ "$resolution" = 2160p ] || \
                   { [ -n "$metacritic" ] && [ "$metacritic" -ge 85 ] 2>/dev/null; } || \
                   { [ -n "$rotten" ] && [ "$rotten" -ge 90 ] 2>/dev/null; } || \
                   { [ -n "$imdb" ] && [ "$imdb_votes" -ge 50000 ] 2>/dev/null && awk -v rating="$imdb" 'BEGIN { exit !(rating >= 8.0) }'; }; then
                    recommendation=REVIEW
                fi
            fi
            ;;
    esac

    [ "$recommendation" = KEEP ] && keep=$((keep + 1))
    [ "$recommendation" = REVIEW ] && review=$((review + 1))

    csv_escape "$title"; printf ','
    csv_escape "$year"; printf ','
    csv_escape "$storage"; printf ','
    csv_escape "$quality"; printf ','
    csv_escape "$resolution"; printf ','
    csv_escape "$video"; printf ','
    csv_escape "$audio"; printf ','
    csv_escape "$gib"; printf ','
    csv_escape "$bitrate"; printf ','
    csv_escape "$imdb"; printf ','
    csv_escape "$imdb_votes"; printf ','
    csv_escape "$metacritic"; printf ','
    csv_escape "$rotten"; printf ','
    csv_escape "$popularity"; printf ','
    csv_escape "$recommendation"; printf ','
    csv_escape "$relative"; printf '\n'
done < "$raw" >> "$csv"

cat > "$output_dir/movie-inventory.md" <<EOF
# Movie Inventory

Generated from Radarr and the current physical/streaming filesystems.

| Metric | Count |
| --- | ---: |
| Radarr movies | $total |
| Physical files | $physical |
| Streaming files | $streaming |
| Missing files | $missing |
| Definite keep | $keep |
| Manual review | $review |

The complete sortable inventory is in [movie-inventory.csv](movie-inventory.csv). Ratings are metadata signals, not automatic archival decisions. REVIEW identifies physical 4K/remux files or strongly acclaimed titles; KEEP contains explicit owner decisions.

## Definite Keep

- *Interstellar* (2014), 4K remux
- *Oppenheimer* (2023), 4K remux
- *Dune* (2021), 4K remux
- *Dune: Part Two* (2024), 4K remux
EOF

printf 'Generated %s and %s\n' "$csv" "$output_dir/movie-inventory.md"
