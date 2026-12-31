package team.winefox.local;

import com.google.gson.JsonObject;

import java.util.Set;

/** A snapshot handed from the I/O worker to the owning server thread. */
record MaidJob(String controller, String binding, String epoch, int generation, long expires,
               String id, int revision, String mode, int done, int goal, String span,
               String result, String target, String gear, String gearName, String art,
               boolean permission) {
    static final Set<String> MODES = Set.of("idle","attack","ranged_attack","crossbow_attack",
            "danmaku_attack","trident_attack","farm","sugar_cane","melon","cocoa","honey",
            "grass","snow","feed","shears","milk","torch","feed_animal","fishing",
            "extinguishing","board_games","gun_attack");
    static final Set<String> FIGHT = Set.of("attack","ranged_attack","crossbow_attack",
            "danmaku_attack","trident_attack","gun_attack");
    static final Set<String> HUNT = Set.of("cow","sheep","either");

    private static String field(JsonObject obj,String key,String otherwise){
        return obj.has(key) ? obj.get(key).getAsString() : otherwise;
    }

    static MaidJob read(LocalWire w,String epoch,JsonObject value,long began){
        if(value==null)return null;
        String mode=field(value,"mode","");
        if(!(MODES.contains(mode)||HUNT.contains(mode)||"rest".equals(mode)||"equip".equals(mode)))return null;
        int goal=value.get("goal").getAsInt(),done=value.get("done").getAsInt();
        if(goal<0||goal>9999||done<0||(goal>0 && goal<=done))return null;
        return new MaidJob(w.controller,w.binding,epoch,value.get("generation").getAsInt(),
            began+1_000_000_000L,value.get("id").getAsString(),value.get("revision").getAsInt(),mode,
            done,goal,field(value,"span","normal"),field(value,"result","any"),
            field(value,"target","auto"),field(value,"gear","auto"),field(value,"gear_name",""),
            field(value,"art",""),value.has("permission")&&value.get("permission").getAsBoolean());
    }

    boolean matches(MaidJob other){
        return other!=null && id.equals(other.id) && revision==other.revision && binding.equals(other.binding);
    }

    boolean valid(LocalWire w,WineFoxLocal.Session session,int enabled){
        return w!=null && enabled==generation && System.nanoTime()<expires && binding.equals(w.binding)
                && controller.equals(w.controller)&&epoch.equals(session.epoch());
    }

    boolean fight(){return FIGHT.contains(mode);}
    boolean hunt(){return HUNT.contains(mode);}
    String nativeId(){return mode.equals("rest")||mode.equals("equip")||hunt()?"idle":mode;}
    boolean wantsArt(){return result.equals("sa")||result.equals("arts");}
}
