package main

import (
	"fmt"
	"math"
	"os"
	"time"
)

const (
	WIDTH     = 640
	HEIGHT    = 360
	MAX_DEPTH = 4
	SAMPLES   = 2
)

type Vec3 struct {
	x, y, z float64
}

func (a Vec3) add(o Vec3) Vec3    { return Vec3{a.x + o.x, a.y + o.y, a.z + o.z} }
func (a Vec3) sub(o Vec3) Vec3    { return Vec3{a.x - o.x, a.y - o.y, a.z - o.z} }
func (a Vec3) mul(s float64) Vec3 { return Vec3{a.x * s, a.y * s, a.z * s} }
func (a Vec3) mulVec(o Vec3) Vec3 { return Vec3{a.x * o.x, a.y * o.y, a.z * o.z} }
func (a Vec3) dot(o Vec3) float64 { return a.x*o.x + a.y*o.y + a.z*o.z }
func (a Vec3) cross(o Vec3) Vec3 {
	return Vec3{a.y*o.z - a.z*o.y, a.z*o.x - a.x*o.z, a.x*o.y - a.y*o.x}
}
func (a Vec3) len() float64 { return math.Sqrt(a.dot(a)) }
func (a Vec3) normalize() Vec3 {
	l := a.len()
	if l > 0.0 {
		return a.mul(1.0 / l)
	}
	return a
}
func (a Vec3) reflect(n Vec3) Vec3 { return a.sub(n.mul(2.0 * a.dot(n))) }

type Sphere struct {
	center       Vec3
	radius       float64
	albedo       Vec3
	reflectivity float64
	specularPow  float64
	specularStr  float64
}

type Hit struct {
	t            float64
	point        Vec3
	normal       Vec3
	albedo       Vec3
	reflectivity float64
	specularPow  float64
	specularStr  float64
}

type Light struct {
	pos   Vec3
	color Vec3
}

func buildScene() []Sphere {
	return []Sphere{
		{Vec3{0.0, 1.15, -4.5}, 1.15, Vec3{0.92, 0.95, 1.0}, 0.78, 180.0, 0.9},
		{Vec3{-2.15, 0.85, -3.7}, 0.85, Vec3{0.86, 0.36, 0.24}, 0.20, 48.0, 0.45},
		{Vec3{2.05, 0.95, -4.0}, 0.95, Vec3{0.16, 0.62, 0.64}, 0.42, 96.0, 0.65},
		{Vec3{-0.95, 0.42, -2.35}, 0.42, Vec3{0.94, 0.68, 0.22}, 0.55, 128.0, 0.8},
		{Vec3{0.95, 0.35, -2.15}, 0.35, Vec3{0.92, 0.89, 0.84}, 0.25, 64.0, 0.5},
		{Vec3{-1.55, 0.55, -6.2}, 0.55, Vec3{0.18, 0.32, 0.78}, 0.38, 72.0, 0.6},
		{Vec3{1.55, 0.58, -6.5}, 0.58, Vec3{0.58, 0.24, 0.52}, 0.35, 64.0, 0.5},
		{Vec3{-0.15, 0.28, -1.9}, 0.28, Vec3{0.20, 0.72, 0.42}, 0.30, 80.0, 0.55},
		{Vec3{0.25, 0.65, -7.8}, 0.65, Vec3{0.78, 0.54, 0.30}, 0.60, 140.0, 0.75},
		{Vec3{-3.8, 1.3, -7.6}, 1.3, Vec3{0.32, 0.38, 0.46}, 0.32, 60.0, 0.5},
		{Vec3{3.9, 1.1, -7.4}, 1.1, Vec3{0.88, 0.85, 0.78}, 0.18, 40.0, 0.35},
	}
}

func remEuclid2(v int64) int64 {
	r := v % 2
	if r < 0 {
		r += 2
	}
	return r
}

func intersectScene(orig, dir Vec3, spheres []Sphere) (Hit, bool) {
	bestT := 1e30
	var best Hit
	found := false

	if dir.y < -1e-6 {
		t := -orig.y / dir.y
		if t > 1e-4 && t < bestT {
			p := orig.add(dir.mul(t))
			if math.Abs(p.x) < 40.0 && p.z > -45.0 && p.z < 10.0 {
				bestT = t
				cx := int64(math.Floor(p.x))
				cz := int64(math.Floor(p.z))
				isLight := remEuclid2(cx+cz) == 0
				albedo := Vec3{0.18, 0.21, 0.26}
				refl := 0.22
				if isLight {
					albedo = Vec3{0.82, 0.80, 0.76}
					refl = 0.14
				}
				best = Hit{t, p, Vec3{0.0, 1.0, 0.0}, albedo, refl, 32.0, 0.2}
				found = true
			}
		}
	}

	for i := 0; i < len(spheres); i++ {
		s := spheres[i]
		oc := orig.sub(s.center)
		b := oc.dot(dir)
		c := oc.dot(oc) - s.radius*s.radius
		disc := b*b - c
		if disc > 0.0 {
			sq := math.Sqrt(disc)
			t := -b - sq
			if t <= 1e-4 {
				t = -b + sq
			}
			if t > 1e-4 && t < bestT {
				bestT = t
				p := orig.add(dir.mul(t))
				n := p.sub(s.center).mul(1.0 / s.radius)
				best = Hit{t, p, n, s.albedo, s.reflectivity, s.specularPow, s.specularStr}
				found = true
			}
		}
	}

	return best, found
}

func clamp01(v float64) float64 {
	if v < 0.0 {
		return 0.0
	}
	if v > 1.0 {
		return 1.0
	}
	return v
}

func skyColor(dir Vec3) Vec3 {
	t := clamp01(0.5 * (dir.y + 1.0))
	horizon := Vec3{0.92, 0.90, 0.86}
	zenith := Vec3{0.22, 0.40, 0.72}
	base := horizon.mul(1.0 - t).add(zenith.mul(t))
	sunDir := Vec3{0.55, 0.48, -0.68}.normalize()
	sunDot := dir.dot(sunDir)
	if sunDot < 0.0 {
		sunDot = 0.0
	}
	halo := math.Pow(sunDot, 32.0)*0.45 + math.Pow(sunDot, 256.0)*1.4
	return base.add(Vec3{1.0, 0.92, 0.76}.mul(halo))
}

func traceRay(orig, dir Vec3, spheres []Sphere, lights []Light, depth int, rayCount *uint64) Vec3 {
	*rayCount++
	hit, ok := intersectScene(orig, dir, spheres)
	if !ok {
		return skyColor(dir)
	}

	fog := clamp01(hit.t * 0.022)
	fogColor := Vec3{0.86, 0.87, 0.90}

	hemi := 0.5 * (hit.normal.y + 1.0)
	ambient := hit.albedo.mulVec(
		Vec3{0.14, 0.16, 0.20}.mul(hemi).add(Vec3{0.06, 0.06, 0.07}))

	color := ambient
	viewDir := dir.mul(-1.0)
	shadowOrig := hit.point.add(hit.normal.mul(1e-3))

	for i := 0; i < len(lights); i++ {
		l := lights[i]
		toLight := l.pos.sub(hit.point)
		dist := toLight.len()
		ldir := toLight.mul(1.0 / dist)
		ndotl := hit.normal.dot(ldir)
		if ndotl <= 0.0 {
			continue
		}

		*rayCount++
		sh, hitShadow := intersectScene(shadowOrig, ldir, spheres)
		if !(hitShadow && sh.t < dist) {
			atten := 1.0 / (1.0 + 0.015*dist*dist)
			diff := hit.albedo.mulVec(l.color).mul(ndotl * atten)
			halfVec := ldir.add(viewDir).normalize()
			specAng := hit.normal.dot(halfVec)
			if specAng < 0.0 {
				specAng = 0.0
			}
			spec := l.color.mul(math.Pow(specAng, hit.specularPow) * hit.specularStr * atten)
			color = color.add(diff).add(spec)
		}
	}

	if depth < MAX_DEPTH && hit.reflectivity > 0.01 {
		rdir := dir.reflect(hit.normal).normalize()
		reflOrig := hit.point.add(hit.normal.mul(1e-3))
		reflCol := traceRay(reflOrig, rdir, spheres, lights, depth+1, rayCount)
		cosTheta := clamp01(viewDir.dot(hit.normal))
		fresnel := hit.reflectivity + (1.0-hit.reflectivity)*math.Pow(1.0-cosTheta, 5.0)*0.5
		color = color.mul(1.0 - fresnel).add(reflCol.mul(fresnel))
	}

	return color.mul(1.0 - fog).add(fogColor.mul(fog))
}

func toByte(linear float64) byte {
	mapped := linear / (1.0 + linear)
	if mapped < 0.0 {
		mapped = 0.0
	}
	gamma := math.Pow(mapped, 1.0/2.2)
	v := gamma*255.0 + 0.5
	if v < 0.0 {
		v = 0.0
	}
	if v > 255.0 {
		v = 255.0
	}
	return byte(v)
}

func fnv1aBytes(data []byte) uint64 {
	var h uint64 = 0xcbf29ce484222325
	for i := 0; i < len(data); i++ {
		h ^= uint64(data[i])
		h *= 0x100000001b3
	}
	return h
}

func main() {
	dumpPath := ""
	args := os.Args
	for i := 1; i+1 < len(args); i++ {
		if args[i] == "--dump" {
			dumpPath = args[i+1]
			i++
		}
	}

	spheres := buildScene()
	lights := []Light{
		{Vec3{6.5, 9.0, 2.0}, Vec3{2.2, 2.0, 1.75}},
		{Vec3{-7.0, 5.5, 1.5}, Vec3{0.65, 0.80, 1.15}},
	}

	camPos := Vec3{0.0, 1.85, 1.65}
	target := Vec3{0.0, 0.85, -4.5}
	forward := target.sub(camPos).normalize()
	right := forward.cross(Vec3{0.0, 1.0, 0.0}).normalize()
	up := right.cross(forward).normalize()
	aspect := float64(WIDTH) / float64(HEIGHT)
	fovScale := math.Tan((48.0 * math.Pi / 180.0) * 0.5)

	pixels := make([]byte, WIDTH*HEIGHT*3)
	var rayCount uint64 = 0
	linearSum := 0.0

	t0 := time.Now()
	for y := 0; y < HEIGHT; y++ {
		for x := 0; x < WIDTH; x++ {
			acc := Vec3{0.0, 0.0, 0.0}
			for sy := 0; sy < SAMPLES; sy++ {
				for sx := 0; sx < SAMPLES; sx++ {
					u := (float64(x) + (float64(sx)+0.5)/float64(SAMPLES)) / float64(WIDTH)
					v := (float64(y) + (float64(sy)+0.5)/float64(SAMPLES)) / float64(HEIGHT)
					px := (2.0*u - 1.0) * aspect * fovScale
					py := (1.0 - 2.0*v) * fovScale
					dir := forward.add(right.mul(px)).add(up.mul(py)).normalize()
					acc = acc.add(traceRay(camPos, dir, spheres, lights, 0, &rayCount))
				}
            }
			inv := 1.0 / float64(SAMPLES*SAMPLES)
			linearSum += (acc.x + acc.y + acc.z) * inv
			idx := (y*WIDTH + x) * 3
			pixels[idx] = toByte(acc.x * inv)
			pixels[idx+1] = toByte(acc.y * inv)
			pixels[idx+2] = toByte(acc.z * inv)
		}
	}
	elapsedNs := uint64(time.Since(t0).Nanoseconds())

	checksum := fnv1aBytes(pixels)
	var rSum, gSum, bSum uint64
	for i := 0; i < WIDTH*HEIGHT; i++ {
		rSum += uint64(pixels[i*3])
		gSum += uint64(pixels[i*3+1])
		bSum += uint64(pixels[i*3+2])
	}

	if dumpPath != "" {
		header := fmt.Sprintf("P6\n%d %d\n255\n", WIDTH, HEIGHT)
		out := make([]byte, 0, len(header)+len(pixels))
		out = append(out, header...)
		out = append(out, pixels...)
		if err := os.WriteFile(dumpPath, out, 0644); err != nil {
			panic(err)
		}
	}

	mrays := float64(rayCount) * 1000.0 / float64(elapsedNs)
	fmt.Println("WORKLOAD=02_raytracer")
	fmt.Printf("TIME_NS=%d\n", elapsedNs)
	fmt.Printf("THROUGHPUT=%.6f\n", mrays)
	fmt.Println("THROUGHPUT_UNIT=Mrays/s")
	fmt.Printf("RAY_COUNT=%d\n", rayCount)
	fmt.Printf("LINEAR_SUM=%.12f\n", linearSum)
	fmt.Printf("RGB_SUM=%d,%d,%d\n", rSum, gSum, bSum)
	fmt.Printf("CHECKSUM=%016x:%d\n", checksum, rayCount)
}
