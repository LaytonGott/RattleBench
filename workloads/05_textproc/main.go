package main

import (
	"fmt"
	"math"
	"time"
)

const (
	corpusTargetBytes = 36 * 1024 * 1024
	vocabSize         = 4096
)

func splitmix64(state *uint64) uint64 {
	*state += 0x9e3779b97f4a7c15
	z := *state
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
	z = (z ^ (z >> 27)) * 0x94d049bb133111eb
	return z ^ (z >> 31)
}

func generateCorpus() []byte {
	var rng uint64 = 0x517cc1b727220a95
	alphabet := "abcdefghijklmnopqrstuvwxyz"
	vocab := make([][]byte, 0, vocabSize)
	for i := 0; i < vocabSize; i++ {
		length := 3 + int(splitmix64(&rng)%9)
		w := make([]byte, length)
		capitalize := (i % 7) == 0
		for j := 0; j < length; j++ {
			ch := alphabet[splitmix64(&rng)%26]
			if capitalize && j == 0 {
				w[j] = ch - 32
			} else {
				w[j] = ch
			}
		}
		vocab = append(vocab, w)
	}

	corpus := make([]byte, 0, corpusTargetBytes+64)
	wordInLine := 0
	var lineNo uint64 = 1
	prefix := "[2026-12-19] info seq="
	for len(corpus) < corpusTargetBytes {
		if wordInLine == 0 {
			corpus = append(corpus, prefix...)
			tmp := lineNo
			var buf [8]byte
			for p := 7; p >= 0; p-- {
				buf[p] = byte('0' + (tmp % 10))
				tmp /= 10
			}
			corpus = append(corpus, buf[:]...)
			corpus = append(corpus, ':', ' ')
			lineNo++
		}
		r := splitmix64(&rng)
		u := float64(r) / float64(uint64(math.MaxUint64))
		idx := int((u * u * u) * float64(vocabSize))
		if idx >= vocabSize {
			idx = vocabSize - 1
		}
		corpus = append(corpus, vocab[idx]...)
		wordInLine++

		sep := splitmix64(&rng) & 31
		if wordInLine >= 12 {
			corpus = append(corpus, '.', '\n')
			wordInLine = 0
		} else if sep == 0 {
			corpus = append(corpus, ',', ' ')
		} else if sep == 1 {
			corpus = append(corpus, ';', ' ')
		} else if sep == 2 {
			corpus = append(corpus, ' ', '-', ' ')
		} else {
			corpus = append(corpus, ' ')
		}
	}
	return corpus
}

type Entry struct {
	hash   uint64
	offset uint32
	length uint32
	count  uint64
}

func asciiLower(b byte) byte {
	if b >= 'A' && b <= 'Z' {
		return b | 32
	}
	return b
}

func isAsciiAlpha(b byte) bool {
	return (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z')
}

func eqIgnoreAsciiCase(data []byte, off1, off2, length int) bool {
	for k := 0; k < length; k++ {
		if asciiLower(data[off1+k]) != asciiLower(data[off2+k]) {
			return false
		}
	}
	return true
}

func lexCmpIgnoreCase(data []byte, e1, e2 Entry) int {
	minLen := int(e1.length)
	if int(e2.length) < minLen {
		minLen = int(e2.length)
	}
	o1 := int(e1.offset)
	o2 := int(e2.offset)
	for k := 0; k < minLen; k++ {
		a := asciiLower(data[o1+k])
		b := asciiLower(data[o2+k])
		if a < b {
			return -1
		}
		if a > b {
			return 1
		}
	}
	if e1.length < e2.length {
		return -1
	}
	if e1.length > e2.length {
		return 1
	}
	return 0
}

type WordTable struct {
	entries []Entry
	length  int
	mask    uint64
}

func newWordTable(cap int) *WordTable {
	c := 1024
	for c < cap {
		c <<= 1
	}
	return &WordTable{
		entries: make([]Entry, c),
		length:  0,
		mask:    uint64(c - 1),
	}
}

func (t *WordTable) grow() {
	newCap := len(t.entries) * 2
	newMask := uint64(newCap - 1)
	newEntries := make([]Entry, newCap)
	for i := 0; i < len(t.entries); i++ {
		e := t.entries[i]
		if e.count != 0 {
			idx := e.hash & newMask
			for newEntries[idx].count != 0 {
				idx = (idx + 1) & newMask
			}
			newEntries[idx] = e
		}
	}
	t.entries = newEntries
	t.mask = newMask
}

func (t *WordTable) bump(data []byte, hash uint64, offset, wlen int) {
	if (t.length+1)*10 > len(t.entries)*7 {
		t.grow()
	}
	idx := hash & t.mask
	for {
		cur := &t.entries[idx]
		if cur.count == 0 {
			*cur = Entry{
				hash:   hash,
				offset: uint32(offset),
				length: uint32(wlen),
				count:  1,
			}
			t.length++
			return
		}
		if cur.hash == hash && int(cur.length) == wlen &&
			eqIgnoreAsciiCase(data, int(cur.offset), offset, wlen) {
			cur.count++
			return
		}
		idx = (idx + 1) & t.mask
	}
}

func processCorpus(data []byte) (uint64, int, uint64) {
	table := newWordTable(8192)
	var totalTokens uint64 = 0
	n := len(data)
	i := 0

	for i < n {
		for i < n && !isAsciiAlpha(data[i]) {
			i++
		}
		if i >= n {
			break
		}
		start := i
		var h uint64 = 0xcbf29ce484222325
		for i < n && isAsciiAlpha(data[i]) {
			h ^= uint64(asciiLower(data[i]))
			h *= 0x100000001b3
			i++
		}
		table.bump(data, h, start, i-start)
		totalTokens++
	}

	var top [10]Entry
	topLen := 0
	for idx := 0; idx < len(table.entries); idx++ {
		e := table.entries[idx]
		if e.count == 0 {
			continue
		}
		if topLen == 10 {
			last := top[9]
			if e.count < last.count || (e.count == last.count && lexCmpIgnoreCase(data, e, last) >= 0) {
				continue
			}
		}
		var pos int
		if topLen < 10 {
			pos = topLen
			topLen++
		} else {
			pos = 9
		}
		top[pos] = e
		for pos > 0 {
			prev := top[pos-1]
			better := top[pos].count > prev.count ||
				(top[pos].count == prev.count && lexCmpIgnoreCase(data, top[pos], prev) < 0)
			if better {
				top[pos-1] = top[pos]
				top[pos] = prev
				pos--
			} else {
				break
			}
		}
	}

	var check uint64 = 0xcbf29ce484222325
	check ^= totalTokens
	check *= 0x100000001b3
	check ^= uint64(table.length)
	check *= 0x100000001b3
	for k := 0; k < topLen; k++ {
		check ^= top[k].hash
		check *= 0x100000001b3
		check ^= top[k].count
		check *= 0x100000001b3
	}

	return totalTokens, table.length, check
}

func main() {
	corpus := generateCorpus()

	t0 := time.Now()
	totalTokens, uniqueWords, checksum := processCorpus(corpus)
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	mbPerSec := float64(len(corpus)) * 1000.0 / float64(elapsedNs)
	fmt.Println("WORKLOAD=05_textproc")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", mbPerSec)
	fmt.Println("THROUGHPUT_UNIT=MB/s")
	fmt.Printf("CORPUS_BYTES=%d\n", len(corpus))
	fmt.Printf("TOTAL_TOKENS=%d\n", totalTokens)
	fmt.Printf("UNIQUE_WORDS=%d\n", uniqueWords)
	fmt.Printf("CHECKSUM=%016x:%d:%d\n", checksum, totalTokens, uniqueWords)
}
