package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.ai.brain.task.MaidBoardGameTask;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.block.BlockGomoku;
import com.github.tartaricacid.touhoulittlemaid.block.BlockCChess;
import com.github.tartaricacid.touhoulittlemaid.block.BlockWChess;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.core.BlockPos;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import team.winefox.local.WorkGoods;

@Mixin(value=MaidBoardGameTask.class,remap=false)
abstract class WorkBoard {
    @Unique private String pcar$board="";
    @Inject(method="findGameBlock",at=@At("HEAD"))
    private void pcar$which(ServerLevel level,EntityMaid m,CallbackInfoReturnable<BlockPos> ci){
        pcar$board=WorkGoods.board(m);
    }
    @Inject(method="isOccupied",at=@At("HEAD"),cancellable=true)
    private void pcar$pick(ServerLevel level,BlockPos pos,CallbackInfoReturnable<Boolean> ci){
        var block=level.getBlockState(pos).getBlock();
        boolean matches=switch(pcar$board){
            case "gomoku"->block instanceof BlockGomoku;
            case "chess"->block instanceof BlockWChess;
            case "xiangqi"->block instanceof BlockCChess;
            default->true;
        };
        if(!matches)ci.setReturnValue(true);
    }
}
