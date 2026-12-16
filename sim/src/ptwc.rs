//! Reader for the PTWC container written by pipeline/pune_twin/bake.py (little endian, 8-byte aligned sections).
//! Mirrors `bake.unpack`: every offset, count and dtype is checked, nothing reads outside the buffer.

use std::collections::HashMap;

const HEADER: usize = 12;
const ENTRY: usize = 40;

#[derive(Debug, Clone, Copy, PartialEq)]
enum Dtype {
    U8,
    U16,
    U32,
    I32,
    I64,
    F32,
}

impl Dtype {
    fn parse(s: &str) -> Option<Dtype> {
        Some(match s {
            "u8" => Dtype::U8,
            "u16" => Dtype::U16,
            "u32" => Dtype::U32,
            "i32" => Dtype::I32,
            "i64" => Dtype::I64,
            "f32" => Dtype::F32,
            _ => return None,
        })
    }
    fn size(self) -> usize {
        match self {
            Dtype::U8 => 1,
            Dtype::U16 => 2,
            Dtype::U32 | Dtype::I32 | Dtype::F32 => 4,
            Dtype::I64 => 8,
        }
    }
}

pub struct Container {
    sections: HashMap<String, (Dtype, Vec<u8>)>,
}

fn cstr(b: &[u8]) -> String {
    let end = b.iter().position(|&c| c == 0).unwrap_or(b.len());
    String::from_utf8_lossy(&b[..end]).into_owned()
}

impl Container {
    pub fn parse(data: &[u8]) -> Result<Container, String> {
        if data.len() < HEADER {
            return Err("truncated header".into());
        }
        if &data[0..4] != b"PTWC" || u32::from_le_bytes(data[4..8].try_into().unwrap()) != 1 {
            return Err("not a chunk file".into());
        }
        let n = u32::from_le_bytes(data[8..12].try_into().unwrap()) as usize;
        if n > (data.len() - HEADER) / ENTRY {
            return Err("truncated section table".into());
        }
        let mut sections = HashMap::new();
        for i in 0..n {
            let p = HEADER + ENTRY * i;
            let name = cstr(&data[p..p + 16]);
            let dt = Dtype::parse(&cstr(&data[p + 16..p + 24])).ok_or("unknown dtype")?;
            let count = u64::from_le_bytes(data[p + 24..p + 32].try_into().unwrap());
            let off = u64::from_le_bytes(data[p + 32..p + 40].try_into().unwrap());
            let bytes = count.checked_mul(dt.size() as u64).ok_or("section outside file")?;
            let end = off.checked_add(bytes).ok_or("section outside file")?;
            if off % 8 != 0 || end > data.len() as u64 {
                return Err("section outside file".into());
            }
            sections.insert(name, (dt, data[off as usize..end as usize].to_vec()));
        }
        Ok(Container { sections })
    }

    fn get(&self, name: &str, want: Dtype) -> Result<&[u8], String> {
        match self.sections.get(name) {
            Some((dt, b)) if *dt == want => Ok(b),
            Some(_) => Err(format!("section {name} has another dtype")),
            None => Err(format!("section {name} missing")),
        }
    }
    pub fn u8s(&self, name: &str) -> Result<Vec<u8>, String> {
        Ok(self.get(name, Dtype::U8)?.to_vec())
    }
    pub fn u32s(&self, name: &str) -> Result<Vec<u32>, String> {
        Ok(self.get(name, Dtype::U32)?.chunks_exact(4).map(|c| u32::from_le_bytes(c.try_into().unwrap())).collect())
    }
    pub fn i64s(&self, name: &str) -> Result<Vec<i64>, String> {
        Ok(self.get(name, Dtype::I64)?.chunks_exact(8).map(|c| i64::from_le_bytes(c.try_into().unwrap())).collect())
    }
    pub fn f32s(&self, name: &str) -> Result<Vec<f32>, String> {
        Ok(self.get(name, Dtype::F32)?.chunks_exact(4).map(|c| f32::from_le_bytes(c.try_into().unwrap())).collect())
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// Same layout as bake.pack, for tests.
    pub fn pack(sections: &[(&str, &str, Vec<u8>, usize)]) -> Vec<u8> {
        let off = HEADER + ENTRY * sections.len();
        let mut entries = vec![];
        let mut body: Vec<u8> = vec![];
        for (name, dt, bytes, count) in sections {
            while (off + body.len()) % 8 != 0 {
                body.push(0);
            }
            let at = off + body.len();
            let mut e = vec![0u8; ENTRY];
            e[..name.len()].copy_from_slice(name.as_bytes());
            e[16..16 + dt.len()].copy_from_slice(dt.as_bytes());
            e[24..32].copy_from_slice(&(*count as u64).to_le_bytes());
            e[32..40].copy_from_slice(&(at as u64).to_le_bytes());
            entries.push(e);
            body.extend_from_slice(bytes);
        }
        let mut out = b"PTWC".to_vec();
        out.extend_from_slice(&1u32.to_le_bytes());
        out.extend_from_slice(&(sections.len() as u32).to_le_bytes());
        for e in entries {
            out.extend(e);
        }
        out.extend(body);
        out
    }

    pub fn f32b(v: &[f32]) -> Vec<u8> {
        v.iter().flat_map(|x| x.to_le_bytes()).collect()
    }
    pub fn u32b(v: &[u32]) -> Vec<u8> {
        v.iter().flat_map(|x| x.to_le_bytes()).collect()
    }
    pub fn i64b(v: &[i64]) -> Vec<u8> {
        v.iter().flat_map(|x| x.to_le_bytes()).collect()
    }

    #[test]
    fn round_trip_and_rejections() {
        let data = pack(&[("a", "f32", f32b(&[1.5, 2.5]), 2), ("b", "i64", i64b(&[-7]), 1), ("c", "u8", vec![9, 8, 7], 3)]);
        let c = Container::parse(&data).unwrap();
        assert_eq!(c.f32s("a").unwrap(), vec![1.5, 2.5]);
        assert_eq!(c.i64s("b").unwrap(), vec![-7]);
        assert_eq!(c.u8s("c").unwrap(), vec![9, 8, 7]);
        assert!(c.f32s("b").is_err() && c.u32s("zz").is_err());
        assert!(Container::parse(&data[..8]).is_err());
        let mut bad = data.clone();
        bad[0] = b'X';
        assert!(Container::parse(&bad).is_err());
        assert!(Container::parse(&data[..data.len() - 5]).is_err()); // section runs past the end
        let mut huge = data.clone();
        huge[HEADER + 24..HEADER + 32].copy_from_slice(&u64::MAX.to_le_bytes());
        assert!(Container::parse(&huge).is_err());
        let mut odd = data.clone();
        odd[HEADER + 32] = 5; // unaligned offset
        assert!(Container::parse(&odd).is_err());
    }
}
