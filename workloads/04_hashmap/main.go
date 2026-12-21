package main

import (
	"fmt"
	"math"
	"time"
)

const (
	N        = 800000
	emptyKey = math.MaxUint64
)

func splitmix64(x uint64) uint64 {
	x += 0x9e3779b97f4a7c15
	x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9
	x = (x ^ (x >> 27)) * 0x94d049bb133111eb
	return x ^ (x >> 31)
}

func hashKey(k uint64) uint64 {
	z := k * 0x9e3779b97f4a7c15
	z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
	return z ^ (z >> 27)
}

type HashMapU64 struct {
	keys   []uint64
	vals   []uint64
	length int
	mask   uint64
}

func newHashMapU64(cap int) *HashMapU64 {
	c := 16
	for c < cap {
		c <<= 1
	}
	keys := make([]uint64, c)
	for i := range keys {
		keys[i] = emptyKey
	}
	return &HashMapU64{
		keys:   keys,
		vals:   make([]uint64, c),
		length: 0,
		mask:   uint64(c - 1),
	}
}

func (m *HashMapU64) grow() {
	newCap := len(m.keys) * 2
	newMask := uint64(newCap - 1)
	newKeys := make([]uint64, newCap)
	for i := range newKeys {
		newKeys[i] = emptyKey
	}
	newVals := make([]uint64, newCap)
	for i := 0; i < len(m.keys); i++ {
		k := m.keys[i]
		if k != emptyKey {
			idx := hashKey(k) & newMask
			for newKeys[idx] != emptyKey {
				idx = (idx + 1) & newMask
			}
			newKeys[idx] = k
			newVals[idx] = m.vals[i]
		}
	}
	m.keys = newKeys
	m.vals = newVals
	m.mask = newMask
}

func (m *HashMapU64) insert(key, val uint64) {
	if (m.length+1)*10 > len(m.keys)*7 {
		m.grow()
	}
	idx := hashKey(key) & m.mask
	for {
		cur := m.keys[idx]
		if cur == emptyKey {
			m.keys[idx] = key
			m.vals[idx] = val
			m.length++
			return
		}
		if cur == key {
			m.vals[idx] = val
			return
		}
		idx = (idx + 1) & m.mask
	}
}

func (m *HashMapU64) get(key uint64) (uint64, bool) {
	idx := hashKey(key) & m.mask
	for {
		cur := m.keys[idx]
		if cur == key {
			return m.vals[idx], true
		}
		if cur == emptyKey {
			return 0, false
		}
		idx = (idx + 1) & m.mask
	}
}

func (m *HashMapU64) remove(key uint64) bool {
	idx := hashKey(key) & m.mask
	for {
		cur := m.keys[idx]
		if cur == emptyKey {
			return false
		}
		if cur == key {
			break
		}
		idx = (idx + 1) & m.mask
	}
	empty := idx
	scan := (idx + 1) & m.mask
	for {
		k := m.keys[scan]
		if k == emptyKey {
			break
		}
		home := hashKey(k) & m.mask
		distScan := (scan - home) & m.mask
		distEmpty := (empty - home) & m.mask
		if distEmpty < distScan {
			m.keys[empty] = k
			m.vals[empty] = m.vals[scan]
			empty = scan
		}
		scan = (scan + 1) & m.mask
	}
	m.keys[empty] = emptyKey
	m.length--
	return true
}

func main() {
	keys := make([]uint64, N)
	reinsertKeys := make([]uint64, N/2)
	lookup1 := make([]uint64, N*2)
	lookup2 := make([]uint64, N*2)

	for i := 0; i < N; i++ {
		keys[i] = splitmix64(uint64(i)) & 0xFFFFFFFFFFFFFFFE
	}
	for i := 0; i < N/2; i++ {
		reinsertKeys[i] = splitmix64(uint64(N+i)) & 0xFFFFFFFFFFFFFFFE
	}
	for i := 0; i < N*2; i++ {
		r := splitmix64(uint64(2*N + i))
		if (i & 1) == 0 {
			lookup1[i] = keys[r%uint64(N)]
		} else {
			lookup1[i] = r & 0xFFFFFFFFFFFFFFFE
		}
	}
	for i := 0; i < N*2; i++ {
		r := splitmix64(uint64(5*N + i))
		if (i & 1) == 0 {
			lookup2[i] = keys[r%uint64(N)]
		} else {
			lookup2[i] = reinsertKeys[r%uint64(N/2)]
		}
	}

	t0 := time.Now()
	m := newHashMapU64(16)
	var acc uint64 = 0

	for i := 0; i < N; i++ {
		m.insert(keys[i], uint64(i)^0xA5A55A5A)
	}
	for i := 0; i < N*2; i++ {
		if v, ok := m.get(lookup1[i]); ok {
			acc += v
		}
	}
	for i := 0; i < N; i += 2 {
		if m.remove(keys[i]) {
			acc += 1
		}
	}
	for j := 0; j < N/2; j++ {
		m.insert(reinsertKeys[j], uint64(j)*31)
	}
	for j := 0; j < N*2; j++ {
		if v, ok := m.get(lookup2[j]); ok {
			acc += v
		}
	}
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	totalOps := float64(N + 2*N + N/2 + N/2 + 2*N)
	mops := totalOps * 1000.0 / float64(elapsedNs)

	fmt.Println("WORKLOAD=04_hashmap")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", mops)
	fmt.Println("THROUGHPUT_UNIT=Mops/s")
	fmt.Printf("FINAL_LEN=%d\n", m.length)
	fmt.Printf("CHECKSUM=%016x:%d\n", acc, m.length)
}
